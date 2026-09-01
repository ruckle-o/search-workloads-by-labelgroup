# Illumio Label Group ⇄ Workload Lookup

A small Python CLI for the Illumio PCE REST API that answers two related questions:

1. **Given a label group, which workloads are in it?** — returns each workload's hostname and network interface IP addresses.
2. **Given a workload's hostname, which label groups is it part of?** — including membership picked up through nested sub-groups.

## Features

- Forward lookup (`--label-group`): fetch every workload that carries at least one label belonging to a named label group.
- Reverse lookup (`--hostname`): fetch every label group that a workload's labels put it in.
- Handles arbitrarily deep **nested label groups** (sub-groups of sub-groups) in both directions.
- Output as a formatted table, CSV, or JSON — to stdout or a file.
- Credentials and PCE connection details come from environment variables by default, so nothing sensitive needs to land in shell history or be committed to a repo.

## Requirements

- Python 3.7+
- The [`requests`](https://pypi.org/project/requests/) library

```bash
pip install -r requirements.txt
```

## Setup

Create an Illumio API user in your PCE with read access to workloads and labels/label groups, then export its credentials along with your PCE connection details:

```bash
export PCE_URL=pce.mycompany.com        # hostname or full URL; port optional here
export PCE_PORT=8443                    # only used if PCE_URL has no port (default: 8443)
export PCE_ORG_ID=1                     # your Illumio org ID (default: 1)
export ILLUMIO_API_KEY=api_xxxxxxxxxxxx
export ILLUMIO_API_SECRET=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

Every one of these can also be passed as a command-line flag instead (`--pce-url`, `--port`, `--org-id`, `--api-key`, `--api-secret`), which will override the corresponding environment variable.

## Usage

### Forward: workloads in a label group

```bash
python3 illumio_workloads_by_label_group.py --label-group "Production Apps"
```

```
hostname             interface_name  ip_address   labels           workload_href
-------------------  --------------  -----------  ---------------  --------------------------------
host1.example.com    eth0            10.0.0.5     app:web,env:prod  /api/v2/orgs/1/workloads/w1
host2.example.com    eth0            10.0.0.9     app:web,env:prod  /api/v2/orgs/1/workloads/w2
```

Export as CSV instead:

```bash
python3 illumio_workloads_by_label_group.py \
  --label-group "Production Apps" \
  --format csv \
  --output-file workloads.csv
```

A workload is included if it carries **any** label that belongs to the group — directly or via a nested sub-group — not necessarily all of them.

### Reverse: label groups a workload belongs to

```bash
python3 illumio_workloads_by_label_group.py --hostname host1.example.com
```

```
hostname             label_group_name    label_group_href                              matched_labels
-------------------  -------------------  --------------------------------------------  --------------
host1.example.com    Production Apps      /api/v2/orgs/1/sec_policy/active/label_groups/A  app:web
host1.example.com    All Web Tiers         /api/v2/orgs/1/sec_policy/active/label_groups/B  app:web
```

`matched_labels` shows which of the workload's own labels caused it to match each group, which is useful when a group only picks the workload up through a nested sub-group.

## Command-line reference

| Flag | Env var | Default | Description |
| --- | --- | --- | --- |
| `--label-group NAME` | – | – | Forward lookup. Mutually exclusive with `--hostname`; exactly one is required. |
| `--hostname NAME` | – | – | Reverse lookup. Mutually exclusive with `--label-group`; exactly one is required. |
| `--pce-url` | `PCE_URL` | – | PCE hostname or URL. |
| `--port` | `PCE_PORT` | `8443` | PCE API port, used only if `--pce-url` has no port. |
| `--org-id` | `PCE_ORG_ID` | `1` | Illumio organization ID. |
| `--api-key` | `ILLUMIO_API_KEY` | – | API key/username. |
| `--api-secret` | `ILLUMIO_API_SECRET` | – | API secret. |
| `--policy-version` | – | `active` | `active` or `draft`. Use `draft` if the label group isn't provisioned yet. |
| `--format` | – | `table` | `table`, `csv`, or `json`. |
| `--output-file` | – | stdout | Write output to a file instead of printing it. |
| `--insecure` | – | off | Skip TLS certificate verification (self-signed PCE certs). |
| `--page-size` | – | `500` | Workloads fetched per page (forward lookup only). |

## How matching works

Illumio label groups can nest — a group can contain sub-groups, which can contain their own sub-groups. Both lookups resolve that nesting recursively:

- **Forward:** the named label group is expanded to the full set of labels it contains, at every nesting depth, then workloads are queried for any label in that set.
- **Reverse:** every label group in the org is expanded the same way, and any group whose expanded set overlaps the workload's own labels is reported — so a workload shows up under a top-level group even if the actual matching label only lives on one of its nested sub-groups.

## Notes and assumptions

- The reverse lookup has no dedicated PCE endpoint ("label groups containing workload X"), so it fetches the full label group list once and checks each one locally — one paginated API call plus a handful of sub-group lookups, not one call per group.
- Label group and workload lookups match on **exact** name/hostname; if no exact match is found, the script lists similar names it did find (the PCE's `name`/`hostname` filters are substring-based) to help you spot typos.
- The forward lookup relies on the PCE's `labels` query filter on `GET /workloads`, expressed as a JSON array of single-item arrays (OR semantics across labels). If your PCE version behaves differently, the script prints the full HTTP error body to help diagnose it.
- Only lightly tested against a mocked API, not a live PCE — verify against your environment before relying on it for anything automated.

## License

No license file is included. Add one (e.g. MIT, Apache-2.0) appropriate for your organization before publishing this repository.
