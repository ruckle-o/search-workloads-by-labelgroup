#!/usr/bin/env python3
"""
illumio_workloads_by_label_group.py

Two lookups against the Illumio PCE, in one script:

  1. Forward (--label-group NAME): fetch all workloads whose labels match a
     given Label Group (a workload matches if it carries AT LEAST ONE of the
     labels contained in the group, including labels pulled in via nested
     sub-groups), and print/export each workload's hostname and interface IP
     addresses.

  2. Reverse (--hostname NAME): given a workload's hostname, list every
     label group it belongs to — i.e. every label group whose resolved
     label set (including nested sub-groups) intersects the workload's own
     labels.

PCE connection details and API credentials are read from environment
variables (recommended so secrets never land in shell history), with
optional command-line overrides:

    PCE_URL              PCE hostname or URL, e.g. "pce.mycompany.com" or
                          "https://pce.mycompany.com" (port may be included)
    PCE_PORT              PCE API port (default: 8443, ignored if PCE_URL
                          already includes a port)
    PCE_ORG_ID             Illumio organization ID (default: 1)
    ILLUMIO_API_KEY        Illumio API key/username (an API user's key id)
    ILLUMIO_API_SECRET     Illumio API secret (the API user's secret)

Usage:
    export PCE_URL=pce.mycompany.com
    export PCE_ORG_ID=1
    export ILLUMIO_API_KEY=api_xxxxxxxxxxxx
    export ILLUMIO_API_SECRET=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx

    # Forward: workloads in a label group
    python3 illumio_workloads_by_label_group.py --label-group "Production Apps"
    python3 illumio_workloads_by_label_group.py --label-group "Production Apps" \\
        --format csv --output-file workloads.csv

    # Reverse: which label groups is this workload part of
    python3 illumio_workloads_by_label_group.py --hostname host1.example.com

Notes:
    - Both lookups use the "active" policy version by default; pass
      --policy-version draft to read unprovisioned label groups.
    - Forward matching semantics: a workload is included if it has ANY label
      that is a member of the specified label group (directly or via a
      nested sub-group), not necessarily all of them. Reverse matching uses
      the same rule in the other direction: a label group is included if it
      (directly, or via a nested sub-group) contains ANY of the workload's
      labels.
    - Forward mode uses the PCE's documented "labels" filter on
      GET /workloads, which takes a JSON array of arrays (AND within an
      inner array, OR across outer arrays). Here each label gets its own
      single-item inner array, producing an OR-of-labels query.
    - Reverse mode has no equivalent "give me label groups containing this
      workload" endpoint, so it fetches every label group in the org and
      checks each one's resolved label set against the workload's labels.
      That's one paginated GET plus a handful of sub-group lookups, not one
      call per label group, so it stays cheap even in larger orgs.
"""

import argparse
import csv
import io
import json
import os
import sys
from urllib.parse import urlparse

import requests
import urllib3


def env_default(name, default=None):
    return os.environ.get(name, default)


def parse_args():
    parser = argparse.ArgumentParser(
        description="Illumio label group <-> workload lookups: fetch "
        "workloads (hostname + interface IPs) for a label group, or the "
        "label groups a given workload hostname belongs to.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument(
        "--label-group",
        help="Forward lookup: exact name of a label group. Lists workloads "
        "that carry any of its labels (incl. nested sub-groups).",
    )
    mode_group.add_argument(
        "--hostname",
        help="Reverse lookup: exact hostname of a workload. Lists every "
        "label group that workload belongs to (incl. nested sub-groups).",
    )
    parser.add_argument(
        "--pce-url",
        default=env_default("PCE_URL"),
        help="PCE hostname or URL (env: PCE_URL).",
    )
    parser.add_argument(
        "--port",
        default=env_default("PCE_PORT", "8443"),
        help="PCE API port, used only if --pce-url has no port (env: PCE_PORT).",
    )
    parser.add_argument(
        "--org-id",
        default=env_default("PCE_ORG_ID", "1"),
        help="Illumio organization ID (env: PCE_ORG_ID).",
    )
    parser.add_argument(
        "--api-key",
        default=env_default("ILLUMIO_API_KEY"),
        help="Illumio API key/username (env: ILLUMIO_API_KEY).",
    )
    parser.add_argument(
        "--api-secret",
        default=env_default("ILLUMIO_API_SECRET"),
        help="Illumio API secret (env: ILLUMIO_API_SECRET).",
    )
    parser.add_argument(
        "--policy-version",
        choices=["active", "draft"],
        default="active",
        help="Which policy version to read the label group from.",
    )
    parser.add_argument(
        "--format",
        choices=["table", "csv", "json"],
        default="table",
        help="Output format.",
    )
    parser.add_argument(
        "--output-file",
        help="Write output to this file instead of stdout.",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Skip TLS certificate verification (e.g. self-signed PCE certs).",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=500,
        help="Number of workloads to fetch per page.",
    )
    return parser.parse_args()


def build_base_url(pce_url, port):
    if not pce_url:
        raise SystemExit("Error: PCE URL is required (--pce-url or PCE_URL).")
    if not pce_url.startswith("http://") and not pce_url.startswith("https://"):
        pce_url = f"https://{pce_url}"
    parsed = urlparse(pce_url)
    netloc = parsed.netloc
    if ":" not in netloc:
        netloc = f"{netloc}:{port}"
    return f"{parsed.scheme}://{netloc}/api/v2"


class IllumioClient:
    def __init__(self, pce_url, port, org_id, api_key, api_secret, verify=True):
        if not api_key or not api_secret:
            raise SystemExit(
                "Error: API key and secret are required "
                "(--api-key/--api-secret or ILLUMIO_API_KEY/ILLUMIO_API_SECRET)."
            )
        self.base_url = build_base_url(pce_url, port)
        self.org_id = org_id
        self.session = requests.Session()
        self.session.auth = (api_key, api_secret)
        self.session.headers.update(
            {"Accept": "application/json", "Content-Type": "application/json"}
        )
        self.session.verify = verify

    def get(self, path, params=None):
        url = f"{self.base_url}{path}"
        resp = self.session.get(url, params=params, timeout=60)
        if not resp.ok:
            raise SystemExit(
                f"Error: GET {resp.url} failed with {resp.status_code}: {resp.text}"
            )
        return resp

    def find_label_group(self, name, policy_version):
        """Look up a label group by exact name. Raises with helpful info if
        not found (the PCE's name filter is substring-based)."""
        resp = self.get(
            f"/orgs/{self.org_id}/sec_policy/{policy_version}/label_groups",
            params={"name": name, "max_results": 500},
        )
        candidates = resp.json()
        exact = [lg for lg in candidates if lg.get("name") == name]
        if exact:
            return exact[0]
        if candidates:
            names = ", ".join(sorted({lg.get("name", "") for lg in candidates}))
            raise SystemExit(
                f"Error: no label group named exactly '{name}' in the "
                f"{policy_version} policy. Similar names found: {names}"
            )
        raise SystemExit(
            f"Error: no label group found matching '{name}' in the "
            f"{policy_version} policy. (Try --policy-version draft if it "
            f"hasn't been provisioned yet.)"
        )

    def get_label_group(self, href):
        # href already includes "/api/v2/..."; strip that prefix since
        # self.get() re-adds it via base_url.
        path = href
        if path.startswith("/api/v2"):
            path = path[len("/api/v2"):]
        resp = self.get(path)
        return resp.json()

    def resolve_label_hrefs(self, label_group, seen=None, group_lookup=None):
        """Recursively resolve a label group (and any nested sub-groups) into
        the flat set of member label hrefs.

        If group_lookup (a dict of href -> label group JSON) is provided,
        sub-groups are resolved from it instead of making an API call per
        sub-group — used when we've already fetched every label group in the
        org (see find_label_groups_for_labels)."""
        if seen is None:
            seen = set()
        href = label_group.get("href")
        if href in seen:
            return set()
        seen.add(href)

        label_hrefs = {
            lbl["href"] for lbl in label_group.get("labels", []) if "href" in lbl
        }

        for sub in label_group.get("sub_groups", []) or []:
            sub_href = sub.get("href")
            if not sub_href or sub_href in seen:
                continue
            if group_lookup is not None and sub_href in group_lookup:
                sub_group = group_lookup[sub_href]
            else:
                sub_group = self.get_label_group(sub_href)
            label_hrefs |= self.resolve_label_hrefs(sub_group, seen, group_lookup)

        return label_hrefs

    def fetch_workloads_by_labels(self, label_hrefs, page_size):
        """Fetch all workloads that carry ANY of the given label hrefs."""
        if not label_hrefs:
            return []

        # PCE "labels" filter: JSON array of arrays. Labels inside an inner
        # array are AND'd together; the outer arrays are OR'd. One href per
        # inner array below == "workload has any of these labels".
        labels_param = json.dumps([[href] for href in sorted(label_hrefs)])

        workloads = []
        offset = 0
        while True:
            resp = self.get(
                f"/orgs/{self.org_id}/workloads",
                params={
                    "labels": labels_param,
                    "max_results": page_size,
                    "offset": offset,
                },
            )
            page = resp.json()
            if not isinstance(page, list):
                raise SystemExit(f"Error: unexpected /workloads response: {page}")
            workloads.extend(page)
            if len(page) < page_size:
                break
            offset += page_size
        return workloads

    def find_workload_by_hostname(self, hostname):
        """Look up a single workload by exact hostname. Raises with helpful
        info if not found or if the hostname isn't unique (the PCE's
        hostname filter is substring-based)."""
        resp = self.get(
            f"/orgs/{self.org_id}/workloads",
            params={"hostname": hostname, "max_results": 500},
        )
        candidates = resp.json()
        exact = [wl for wl in candidates if wl.get("hostname") == hostname]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            hrefs = ", ".join(wl.get("href", "") for wl in exact)
            raise SystemExit(
                f"Error: multiple workloads have hostname exactly '{hostname}': "
                f"{hrefs}. This shouldn't normally happen — check for duplicates."
            )
        if candidates:
            names = ", ".join(sorted({wl.get("hostname", "") for wl in candidates}))
            raise SystemExit(
                f"Error: no workload with hostname exactly '{hostname}'. "
                f"Similar hostnames found: {names}"
            )
        raise SystemExit(f"Error: no workload found matching hostname '{hostname}'.")

    def fetch_all_label_groups(self, policy_version, page_size=500):
        """Fetch every label group in the org for the given policy version."""
        groups = []
        offset = 0
        while True:
            resp = self.get(
                f"/orgs/{self.org_id}/sec_policy/{policy_version}/label_groups",
                params={"max_results": page_size, "offset": offset},
            )
            page = resp.json()
            if not isinstance(page, list):
                raise SystemExit(f"Error: unexpected /label_groups response: {page}")
            groups.extend(page)
            if len(page) < page_size:
                break
            offset += page_size
        return groups

    def find_label_groups_for_labels(self, label_hrefs, policy_version):
        """Return [(label_group, matched_label_hrefs), ...] for every label
        group whose resolved label set (including nested sub-groups)
        intersects label_hrefs."""
        all_groups = self.fetch_all_label_groups(policy_version)
        lookup = {g["href"]: g for g in all_groups if g.get("href")}

        matches = []
        for group in all_groups:
            resolved = self.resolve_label_hrefs(group, group_lookup=lookup)
            matched = label_hrefs & resolved
            if matched:
                matches.append((group, matched))
        return matches


def extract_rows(workloads):
    """Flatten workloads into one row per network interface."""
    rows = []
    for wl in workloads:
        hostname = wl.get("hostname") or wl.get("name") or wl.get("href")
        interfaces = wl.get("interfaces") or []
        labels = ",".join(
            f"{lbl.get('key', '')}:{lbl.get('value', '')}"
            for lbl in wl.get("labels", [])
        )
        if not interfaces:
            rows.append(
                {
                    "hostname": hostname,
                    "interface_name": "",
                    "ip_address": "",
                    "labels": labels,
                    "workload_href": wl.get("href", ""),
                }
            )
            continue
        for iface in interfaces:
            rows.append(
                {
                    "hostname": hostname,
                    "interface_name": iface.get("name", ""),
                    "ip_address": iface.get("address", ""),
                    "labels": labels,
                    "workload_href": wl.get("href", ""),
                }
            )
    return rows


def extract_label_group_rows(hostname, workload_labels_by_href, matches):
    """Flatten (label_group, matched_label_hrefs) pairs into one row per
    matching label group."""
    rows = []
    for group, matched_hrefs in matches:
        matched_desc = ",".join(
            f"{workload_labels_by_href.get(h, {}).get('key', '')}:"
            f"{workload_labels_by_href.get(h, {}).get('value', '')}"
            for h in sorted(matched_hrefs)
        )
        rows.append(
            {
                "hostname": hostname,
                "label_group_name": group.get("name", ""),
                "label_group_href": group.get("href", ""),
                "matched_labels": matched_desc,
            }
        )
    return rows


def write_output(rows, fmt, output_file, fieldnames):
    if fmt == "json":
        text = json.dumps(rows, indent=2)
    elif fmt == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
        text = buf.getvalue()
    else:  # table
        widths = {
            f: max([len(f)] + [len(str(r[f])) for r in rows]) for f in fieldnames
        }
        lines = ["  ".join(f.ljust(widths[f]) for f in fieldnames)]
        lines.append("  ".join("-" * widths[f] for f in fieldnames))
        for r in rows:
            lines.append("  ".join(str(r[f]).ljust(widths[f]) for f in fieldnames))
        text = "\n".join(lines)

    if output_file:
        with open(output_file, "w", newline="") as f:
            f.write(text)
            if not text.endswith("\n"):
                f.write("\n")
        print(f"Wrote {len(rows)} row(s) to {output_file}", file=sys.stderr)
    else:
        print(text)


def main():
    args = parse_args()

    if args.insecure:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    client = IllumioClient(
        pce_url=args.pce_url,
        port=args.port,
        org_id=args.org_id,
        api_key=args.api_key,
        api_secret=args.api_secret,
        verify=not args.insecure,
    )

    if args.label_group:
        label_group = client.find_label_group(args.label_group, args.policy_version)
        label_hrefs = client.resolve_label_hrefs(label_group)

        if not label_hrefs:
            raise SystemExit(
                f"Error: label group '{args.label_group}' has no member labels "
                "(directly or via sub-groups)."
            )

        print(
            f"Matched label group '{args.label_group}' "
            f"({len(label_hrefs)} label(s) incl. sub-groups). Fetching workloads...",
            file=sys.stderr,
        )

        workloads = client.fetch_workloads_by_labels(label_hrefs, args.page_size)
        print(f"Found {len(workloads)} matching workload(s).", file=sys.stderr)

        rows = extract_rows(workloads)
        fieldnames = ["hostname", "interface_name", "ip_address", "labels", "workload_href"]
        write_output(rows, args.format, args.output_file, fieldnames)

    else:  # args.hostname
        workload = client.find_workload_by_hostname(args.hostname)
        workload_labels = workload.get("labels", []) or []
        workload_labels_by_href = {
            lbl["href"]: lbl for lbl in workload_labels if "href" in lbl
        }
        label_hrefs = set(workload_labels_by_href.keys())

        if not label_hrefs:
            raise SystemExit(
                f"Error: workload '{args.hostname}' has no labels assigned, so "
                "it can't belong to any label group."
            )

        print(
            f"Workload '{args.hostname}' has {len(label_hrefs)} label(s). "
            "Scanning label groups...",
            file=sys.stderr,
        )

        matches = client.find_label_groups_for_labels(label_hrefs, args.policy_version)
        print(f"Found {len(matches)} matching label group(s).", file=sys.stderr)

        rows = extract_label_group_rows(args.hostname, workload_labels_by_href, matches)
        fieldnames = ["hostname", "label_group_name", "label_group_href", "matched_labels"]
        write_output(rows, args.format, args.output_file, fieldnames)


if __name__ == "__main__":
    main()
