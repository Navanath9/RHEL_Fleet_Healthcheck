# Quick References & Steps  
## RHEL Fleet Servers Healthcheck (Pre, Post & Compare - Report)

## Links / Names Reference Table / Slicing Guide / End-to-End Flow / Job Slicing Table:

## 🔴 Mandate:

> 🟡 **Use the SAME Ticket Number for pre and post checks** to generate an accurate comparison report.

> 🟢 **Best Practices:**
> 
>      1. Check and ensure you have fork and slices as per Job Slicing Guide (JT-2 and JT-4 only) prior running any checks. Setup accordingly if required.
>      2. Validate host lists in both GitHub and Ansible inventories before running any checks.
>      3. Ensure that the server list used for pre‑checks and post‑checks is identical.

---

## 🔗 Quick Links

### 📄 GitHub Inventory
https://githubprod.ibmsl.cloud.group/ventusprod/unix_bau_fleet_rhel_healthchecks/blob/main/inventory/activity_servers.ini

### 🧩 Ansible Project
https://ansible-tower-web-svc-tower.apps.ocplive01.ibmsl.cloud.group/#/projects/5249/details

### 📥 Ansible Inventory Sync
https://ansible-tower-web-svc-tower.apps.ocplive01.ibmsl.cloud.group/#/inventories/inventory/620/sources

### ▶️ Ansible Pre‑Checks Workflow
https://ansible-tower-web-svc-tower.apps.ocplive01.ibmsl.cloud.group/#/templates/workflow_job_template/5285/details

### ▶️ Ansible Post‑Checks Workflow
https://ansible-tower-web-svc-tower.apps.ocplive01.ibmsl.cloud.group/#/templates/workflow_job_template/5286/details

### ▶️ Report Link / Site
http://apptuv9704.onprem.cloud.test.group/healthcheck-reports/

http://apptuv9704.onprem.cloud.test.group/healthcheck-reports/<CHG/INC/PRB/TASK - ID>/

---

## 📘 Names Reference Table

| Field | Value | Action |
|-------|--------|--------|
| **GitHub Repo Name** | `unix_bau_fleet_rhel_healthchecks` | Search repo |
| **GitHub Inventory File** | `activity_servers.ini` | Update before checks |
| **Ansible Project Name** | `lbg_project_unixbau_fleet_rhel_health_checks` | Sync → Successful |
| **Ansible Inventory Name** | `lbg_inventory_unixbau-healthcheck_linux_prod` | Sync → Successful & verify hosts |
| **Ticket Number** | CHG / INC / PRB / TASK | Provide when prompted |
| **Pre‑Checks Template Name** | `lbg_workflow_healthcheck_pre-maintenance_linux_prod` | Launch |
| **Post‑Checks Template Name** | `lbg_workflow_healthcheck_post-maintenance_linux_prod` | Launch |

---

## 🔴 Important & Quick Handy Steps to Remember

### 1. Update GitHub Inventory
Update the inventory file:

```
activity_servers.ini
```

Repository:

```
unix_bau_fleet_rhel_healthchecks
```

> ⚠️ **Do NOT remove the “Central Server” entry.**

---

### 2. Sync the Ansible Project
Go to **Ansible Tower** → Project:

```
lbg_project_unixbau_fleet_rhel_health_checks
```

Click **SYNC** and wait until the status is **Successful**.

---

### 3. Sync Ansible Inventory
Open inventory:

```
lbg_inventory_unixbau-healthcheck_linux_prod
```

Go to **Sources** → **SYNC** → Wait for **Successful**.

Verify that all expected hosts appear under the **Hosts** tab.

---

### 4. Keep the Ticket Number Ready
Accepted formats:
- CHGxxxxxxx
- INCxxxxxxxx
- PRBxxxxxxxx
- TASKxxxxxxx

---

### 5. Run the Pre‑Checks Workflow
```
lbg_workflow_healthcheck_pre-maintenance_linux_prod
```

### 6. Run the Post‑Checks Workflow
```
lbg_workflow_healthcheck_post-maintenance_linux_prod
```

# ⚙️ 4. Slicing Guide — Forks & Job Slicing

# RHEL Fleet Health Check — Job Templates Reference

> **How to read this table:** Each row is one Tower Job Template. Plays run top-to-bottom within each template. The workflow chains templates left-to-right on success. Slicing notes indicate whether Tower job slicing is safe to use on that template.

---

## Workflow-1: Pre-Maintenance Checks
`lbg_workflow_healthcheck_pre_maintenance_linux_prod`

---

### JT-1 — `lbg_jobtemplate_1_wf1_setup_linux_prod`

| Field | Value |
|---|---|
| **Playbook** | `wf1_setup.yml` |
| **Forks** | 1 |
| **Slicing** | Never — always 1 |

| Play | Target | What Happens |
|---|---|---|
| **Play 1** SOCKS tunnel | localhost | Opens secure tunnel via lhop_proxy jumphost |
| **Play 2** Tower scratch dir | localhost | Creates `/scratch/rhel/.../<CHG>/` on Tower node; removes stale scratch dirs older than 1 day |
| **Play 3** Central indir + outdir | central | Creates `/tmp/all_pre_post_reports/<CHG>/` and `/tmp/consolidated_reports/<CHG>/` on apptuv9704 |

---

### JT-2 — `lbg_jobtemplate_2_wf1_fleet_precheck_linux_prod`

| Field | Value |
|---|---|
| **Playbook** | `wf1_fleet.yml` |
| **Forks** | 20–50 |
| **Slicing** | Safe — tune to fleet size |

| Play | Target | What Happens |
|---|---|---|
| **Play 1** SOCKS tunnel | localhost | Re-establishes tunnel — each EE container is isolated |
| **Play 2** PRE health checks | fleet servers (parallel) | Copies script to every server; detects Python version; runs all **64 checks** asynchronously; fetches `pre_*.csv` to Tower scratch |
| **Play 3** Push PRE CSVs → central | central | Copies all `pre_*.csv` from Tower scratch to `/tmp/all_pre_post_reports/<CHG>/` on central; confirms CSV count |

---

### JT-3 — `lbg_jobtemplate_3_wf1_consolidate_pre_linux_prod`

| Field | Value |
|---|---|
| **Playbook** | `wf1_consolidate.yml` |
| **Forks** | 1 |
| **Slicing** | Never — always 1 |

| Play | Target | What Happens |
|---|---|---|
| **Play 1** SOCKS tunnel | localhost | Tunnel for central server connectivity |
| **Play 2** Generate PRE report | central | Runs Python consolidation script in PRE mode; produces `consolidated_pre_report.html` + CSV in `/tmp/consolidated_reports/<CHG>/` |
| **Play 3** Publish PRE report → Apache | central | Copies PRE report to `/var/www/htdocs/healthcheck-reports/<CHG>/`; generates per-window `index.html`; rebuilds top-level index; sets permissions + SELinux context |


**Result after WF1:**
- PRE baseline for all servers stored on central
- PRE consolidated report accessible immediately at `http://apptuv9704/healthcheck-reports/<CHG>/`
- Engineers can review pre-maintenance state while the change window is in progress

---

## Workflow-2: Post-Maintenance Checks
`lbg_workflow_healthcheck_post_maintenance_linux_prod`

---

### JT-4 — `lbg_jobtemplate_3_wf2_fleet_postcheck_linux_prod`

| Field | Value |
|---|---|
| **Playbook** | `wf2_fleet.yml` |
| **Forks** | Same as JT-2 |
| **Slicing** | Safe — must match JT-2 slicing |

| Play | Target | What Happens |
|---|---|---|
| **Play 1** SOCKS tunnel | localhost | Re-establishes tunnel |
| **Play 2** POST health checks | fleet servers (parallel) | Same 64 checks run in POST mode on all servers simultaneously; `post_*.csv` fetched to Tower scratch |
| **Play 3** Push POST CSVs → central | central | Copies all `post_*.csv` alongside pre CSVs on central; central now has complete PRE + POST data for all servers |

---

### JT-5 — `lbg_jobtemplate_4_wf2_fleet_consolidated_linux_prod`

| Field | Value |
|---|---|
| **Playbook** | `wf2_consolidate.yml` |
| **Forks** | 1 |
| **Slicing** | Never — always 1 |

| Play | Target | What Happens |
|---|---|---|
| **Play 1** SOCKS tunnel | localhost | Tunnel for central connectivity |
| **Play 2** Re-generate PRE report | central | Refreshes `consolidated_pre_report.html` — overwrites WF1 version with latest consolidated output |
| **Play 3** Generate POST report | central | Produces `consolidated_post_report.html` covering all fleet servers post-maintenance |
| **Play 4** Generate COMPARE report | central | **Main deliverable.** Produces `consolidated_compare_report.html` — PRE vs POST diff for every check on every server; fleet-wide patterns at ≥90%; downloadable CSV + Excel |
| **Play 5** Archive cleanup | central | ZIP-archives CHG dirs older than 30 days; removes corresponding Apache subdirs; retains last 6 ZIPs (~6 months history) |
| **Play 6** Publish all 3 reports → Apache | central | Copies PRE + POST + COMPARE reports to `/var/www/htdocs/healthcheck-reports/<CHG>/`; updates per-window index; rebuilds top-level index (newest window first); sets permissions + SELinux context |


**Result after WF2:**
- All three reports live at `http://apptuv9704/healthcheck-reports/<CHG>/`
- Top-level index updated — window shows ✓ Complete
- Old windows (>30 days) auto-removed from Apache and ZIP-archived

---

## End-to-End Flow

```
[Trigger WF1 with CHG number]
        │
        ▼
   JT-1 Setup ──────── Creates directories on Tower + central
        │ on success
        ▼
   JT-2 Fleet PRE ───── 64 checks on all servers (parallel)
        │ on success
        ▼
   JT-3 Consolidate PRE ── PRE report generated + published
        │
        └─► http://apptuv9704/healthcheck-reports/<CHG>/
            [PRE ✓]  [POST —]  [COMPARE —]

[Maintenance window takes place]

[Trigger WF2 with same CHG number]
        │
        ▼
   JT-4 Fleet POST ───── 64 checks on all servers (parallel)
        │ on success
        ▼
   JT-5 Consolidate ALL ── PRE + POST + COMPARE generated
                         ── Old windows archived
                         ── All 3 reports published
        │
        └─► http://apptuv9704/healthcheck-reports/<CHG>/
            [PRE ✓]  [POST ✓]  [COMPARE ✓]
```

---

## Job Template Settings - Quick Reference

| Setting | JT-1 Setup | JT-2 Fleet PRE | JT-3 Consolidate PRE | JT-4 Fleet POST | JT-5 Consolidate ALL |
|---|---|---|---|---|---|
| **Playbook** | `wf1_setup.yml` | `wf1_fleet.yml` | `wf1_consolidate.yml` | `wf2_fleet.yml` | `wf2_consolidate.yml` |
| **Forks** | 1 | 20–50 | 1 | Same as JT-2 | 1 |
| **Job Slicing** | 1 (fixed) | 2–10 (tunable) | 1 (fixed) | Same as JT-2 | 1 (fixed) |
| **Timeout (s)** | 600 | 3600 | 900 | 3600 | 1800 |
| **Credentials** | lhop_proxy + unix_cred | lhop_proxy + unix_cred | lhop_proxy + unix_cred | lhop_proxy + unix_cred | lhop_proxy + unix_cred |
| **Survey** | Disabled | Disabled | Disabled | Disabled | Disabled |
| **EE** | lbg_ansible_kyndryl-2.15_calin | lbg_ansible_kyndryl-2.15_calin | lbg_ansible_kyndryl-2.15_calin | lbg_ansible_kyndryl-2.15_calin | lbg_ansible_kyndryl-2.15_calin |

> **Slicing rule:** Only JT-2 and JT-4 (fleet plays) are safe to slice. All setup and consolidation templates must always run as a single slice — they perform one-time operations on localhost or the central server that must never run in parallel.

---

## Job Slicing Guide (JT-2 and JT-4 only)

| Fleet Size | Forks | Slices | Servers per Slice |
|---|---|---|---|
| Up to 20 servers | 20 | 1 | 20 |
| 20–50 servers | 20 | 2 | 25 |
| 50–100 servers | 20 | 5 | 20 |
| 100–200 servers | 50 | 4 | 50 |
| 200–500 servers | 50 | 5 | 100 |
| 500–1000 servers | 50 | 10 | 100 |

---

## 🟢 Recommendations
- **Sweet spot:** 50–100 servers/slice
- **Forks ≥ Servers-per-slice**
- **Never go below 10 servers per slice** — unnecessary Tower overhead
