# Ansible Tower Setup Guide
## RHEL Fleet Pre/Post Health Checks — Full Configuration Reference
### Version: v6 — Push-in-Consolidate Architecture

---

## 1. Tower Objects Summary

| Type | Name |
|------|------|
| **Project** | `lbg_project_unixbau_fleet_rhel_health_checks` |
| **Inventory** | `lbg_inventory_unixbau-healthcheck_linux_prod` |
| **Job Template 1** | `lbg_jobtemplate_1_wfl_setup_linux_prod` |
| **Job Template 2** | `lbg_jobtemplate_2_wfl_fleet_precheck_linux_prod` |
| **Job Template 3** | `lbg_jobtemplate_3_wf2_fleet_postcheck_linux_prod` |
| **Job Template 4** | `lbg_jobtemplate_4_wf2_fleet_consolidated_linux_prod` |
| **Workflow Template 1** | `lbg_workflow_healthcheck_wf1_pre-maintenance_linux_prod` |
| **Workflow Template 2** | `lbg_workflow_healthcheck_post-maintenance_linux_prod` |

---

## 2. Workflow Structure

```
lbg_workflow_healthcheck_wf1_pre-maintenance_linux_prod
  └─[on launch]─► JT-1: wf1_setup.yml          (slice=1, forks=1)
                     └─[on success]─► JT-2: wf1_fleet.yml       (slice=N, forks=20-50)
                                          └─[on success]─► JT-3: wf1_consolidate.yml  (slice=1, forks=1)

lbg_workflow_healthcheck_post-maintenance_linux_prod
  └─[on launch]─► JT-4: wf2_fleet.yml          (slice=N, forks=20-50)
                     └─[on success]─► JT-5: wf2_consolidate.yml  (slice=1, forks=1)
```

**Critical sequencing — why this is safe:**
- Tower "On Success" links guarantee strict ordering
- wf1_consolidate.yml (JT-3) only starts after ALL JT-2 slices complete → all pre_*.csv on scratch
- wf2_consolidate.yml (JT-5) only starts after ALL JT-4 slices complete → all post_*.csv on scratch
- Push executes once per consolidate job — no concurrent writes to central

---

## 3. Pre-requisites

| Item | Value |
|------|-------|
| Project | `lbg_project_unixbau_fleet_rhel_health_checks` |
| Organisation | `lbg` |
| Inventory | `lbg_inventory_unixbau-healthcheck_linux_prod` |
| Credentials | `lhop_proxy` + `unix_cred` |
| Execution Environment | `lbg_ansible_kyndryl-2.15_calin` |
| SOCKS tunnel role | Must be vendored into `roles/ansible-role-event-socks-tunnel` |

**Inventory groups required:**

| Group | Contents |
|-------|----------|
| `fleet_servers` | All RHEL servers to health-check |
| `central` | Exactly one host — `apptuv9704.onprem.cloud.test.group` |

---

## 4. Create the five Job Templates

Navigate to: **Templates → Add → Job Template**

> ⚠️ **"Enable Privilege Escalation" must be UNCHECKED on all templates.**
> All `become` is handled dynamically inside the playbooks per-play.
> Checking this box forces `sudo` inside the EE container on localhost
> plays where sudo does not exist — this will cause failures.

---

### JT-1: lbg_jobtemplate_1_wfl_setup_linux_prod

| Field | Value |
|-------|-------|
| **Name** | `lbg_jobtemplate_1_wfl_setup_linux_prod` |
| **Job Type** | Run |
| **Inventory** | `lbg_inventory_unixbau-healthcheck_linux_prod` |
| **Project** | `lbg_project_unixbau_fleet_rhel_health_checks` |
| **Execution Environment** | `lbg_ansible_kyndryl-2.15_calin` |
| **Playbook** | `playbooks/wf1_setup.yml` |
| **Credentials** | `lhop_proxy`, `unix_cred` |
| **Forks** | `1` |
| **Job Slicing** | `1` ← **never change** |
| **Timeout** | `600` |
| **Enable Privilege Escalation** | ☐ **unchecked** |
| **Survey** | disabled — `change_window_id` comes from Workflow Survey |

**What this template does:**
- Play 1: Establishes SOCKS tunnel
- Play 2: Creates Tower scratch subdir for `change_window_id`
- Play 3: Creates central indir + outdir subdir for `change_window_id`

---

### JT-2: lbg_jobtemplate_2_wfl_fleet_precheck_linux_prod

| Field | Value |
|-------|-------|
| **Name** | `lbg_jobtemplate_2_wfl_fleet_precheck_linux_prod` |
| **Job Type** | Run |
| **Inventory** | `lbg_inventory_unixbau-healthcheck_linux_prod` |
| **Project** | `lbg_project_unixbau_fleet_rhel_health_checks` |
| **Execution Environment** | `lbg_ansible_kyndryl-2.15_calin` |
| **Playbook** | `playbooks/wf1_fleet.yml` |
| **Credentials** | `lhop_proxy`, `unix_cred` |
| **Forks** | see slicing table |
| **Job Slicing** | see slicing table |
| **Timeout** | `3600` |
| **Enable Privilege Escalation** | ☐ **unchecked** |
| **Survey** | disabled |

**What this template does (v6 — 2 plays only):**
- Play 1: Establishes SOCKS tunnel
- Play 2: Runs PRE health checks on all fleet servers, fetches CSVs to Tower scratch

> ℹ️ Push to central is NOT in this template. See JT-3 below.

---

### JT-3: lbg_jobtemplate_3_wfl_consolidate_pre_linux_prod  ← NEW in v6

| Field | Value |
|-------|-------|
| **Name** | `lbg_jobtemplate_3_wfl_consolidate_pre_linux_prod` |
| **Job Type** | Run |
| **Inventory** | `lbg_inventory_unixbau-healthcheck_linux_prod` |
| **Project** | `lbg_project_unixbau_fleet_rhel_health_checks` |
| **Execution Environment** | `lbg_ansible_kyndryl-2.15_calin` |
| **Playbook** | `playbooks/wf1_consolidate.yml` |
| **Credentials** | `lhop_proxy`, `unix_cred` |
| **Forks** | `1` |
| **Job Slicing** | `1` ← **never change** |
| **Timeout** | `900` |
| **Enable Privilege Escalation** | ☐ **unchecked** |
| **Survey** | disabled |

**What this template does (v6 — 4 plays):**
- Play 1: Establishes SOCKS tunnel
- Play 2: **Pushes ALL PRE CSVs from Tower scratch → central** (safe — slice=1, all slices done)
- Play 3: Generates consolidated PRE report on central
- Play 4: Publishes PRE report to Apache

---

### JT-4: lbg_jobtemplate_4_wf2_fleet_postcheck_linux_prod

| Field | Value |
|-------|-------|
| **Name** | `lbg_jobtemplate_4_wf2_fleet_postcheck_linux_prod` |
| **Job Type** | Run |
| **Inventory** | `lbg_inventory_unixbau-healthcheck_linux_prod` |
| **Project** | `lbg_project_unixbau_fleet_rhel_health_checks` |
| **Execution Environment** | `lbg_ansible_kyndryl-2.15_calin` |
| **Playbook** | `playbooks/wf2_fleet.yml` |
| **Credentials** | `lhop_proxy`, `unix_cred` |
| **Forks** | **same value as JT-2** |
| **Job Slicing** | **same value as JT-2** |
| **Timeout** | `3600` |
| **Enable Privilege Escalation** | ☐ **unchecked** |
| **Survey** | disabled |

**What this template does (v6 — 2 plays only):**
- Play 1: Establishes SOCKS tunnel
- Play 2: Runs POST health checks on all fleet servers, fetches CSVs to Tower scratch

> ℹ️ Push to central is NOT in this template. See JT-5 below.

---

### JT-5: lbg_jobtemplate_5_wf2_fleet_consolidated_linux_prod

| Field | Value |
|-------|-------|
| **Name** | `lbg_jobtemplate_5_wf2_fleet_consolidated_linux_prod` |
| **Job Type** | Run |
| **Inventory** | `lbg_inventory_unixbau-healthcheck_linux_prod` |
| **Project** | `lbg_project_unixbau_fleet_rhel_health_checks` |
| **Execution Environment** | `lbg_ansible_kyndryl-2.15_calin` |
| **Playbook** | `playbooks/wf2_consolidate.yml` |
| **Credentials** | `lhop_proxy`, `unix_cred` |
| **Forks** | `1` |
| **Job Slicing** | `1` ← **never change** |
| **Timeout** | `1800` |
| **Enable Privilege Escalation** | ☐ **unchecked** |
| **Survey** | disabled |

**What this template does (v6 — 7 plays):**
- Play 1: Establishes SOCKS tunnel
- Play 2: **Pushes ALL POST CSVs from Tower scratch → central** (safe — slice=1, all slices done)
- Play 3: Re-generates consolidated PRE report on central
- Play 4: Generates consolidated POST report on central
- Play 5: ★ Generates consolidated COMPARE report on central
- Play 6: Age-based cleanup — ZIPs dirs >30 days, keeps last 6 ZIPs
- Play 7: Publishes all 3 reports to Apache

---

## 5. Slicing guide — Forks and Job Slicing values

Set on **JT-2** and **JT-4** only. Always use the **same values on both**.
JT-1, JT-3, JT-5 are always slice=1, forks=1 — never change these.

| Fleet size | Forks | Job Slicing | Servers/slice |
|------------|-------|-------------|---------------|
| ≤ 20       | 20    | 1           | 20            |
| 50         | 20    | 2           | 25            |
| 100        | 20    | 5           | 20            |
| 200        | 50    | 4           | 50            |
| 500        | 50    | 5           | 100           |
| 1000       | 50    | 10          | 100           |

**Scaling note:** Changing the fleet size or slice count requires no
changes to JT-3 or JT-5.  The push and consolidation are slice-count
agnostic — they always process whatever CSVs landed on Tower scratch.

---

## 6. Create the two Workflow Templates

Navigate to: **Templates → Add → Workflow Template**

---

### WT-1: lbg_workflow_healthcheck_wf1_pre-maintenance_linux_prod

| Field | Value |
|-------|-------|
| **Name** | `lbg_workflow_healthcheck_wf1_pre-maintenance_linux_prod` |
| **Organisation** | `lbg` |
| **Inventory** | `lbg_inventory_unixbau-healthcheck_linux_prod` |
| **Description** | `Run BEFORE maintenance window — PRE health checks for all fleet servers` |

#### Survey

| Field | Value |
|-------|-------|
| **Question** | `What is the change/incident/problem ticket number?` |
| **Answer Variable Name** | `change_window_id` |
| **Answer Type** | Text |
| **Required** | ✓ Yes |
| **Minimum Length** | `5` |
| **Maximum Length** | `30` |

#### Workflow Visualiser (v6 — 3 nodes)

```
[Start]
  └──► JT-1: lbg_jobtemplate_1_wfl_setup_linux_prod  (slice=1)
                └─[on success]──►
                    JT-2: lbg_jobtemplate_2_wfl_fleet_precheck_linux_prod  (slice=N)
                              └─[on success]──►
                                  JT-3: lbg_jobtemplate_3_wfl_consolidate_pre_linux_prod  (slice=1)
                                        (push + PRE report + publish)
```

Steps in Visualizer:
1. Start → Add node → JT-1 (setup) → Save
2. Hover JT-1 → `+` → On Success → JT-2 (fleet PRE) → Save
3. Hover JT-2 → `+` → On Success → JT-3 (consolidate PRE) → Save
4. Save workflow

---

### WT-2: lbg_workflow_healthcheck_post-maintenance_linux_prod

| Field | Value |
|-------|-------|
| **Name** | `lbg_workflow_healthcheck_post-maintenance_linux_prod` |
| **Organisation** | `lbg` |
| **Inventory** | `lbg_inventory_unixbau-healthcheck_linux_prod` |
| **Description** | `Run AFTER maintenance window — POST checks and consolidated COMPARE report` |

#### Survey

| Field | Value |
|-------|-------|
| **Question** | `What is the change/incident/problem ticket number?` |
| **Answer Variable Name** | `change_window_id` |
| **Answer Type** | Text |
| **Required** | ✓ Yes |
| **Minimum Length** | `5` |
| **Maximum Length** | `30` |

#### Workflow Visualiser (v6 — 2 nodes)

```
[Start]
  └──► JT-4: lbg_jobtemplate_4_wf2_fleet_postcheck_linux_prod  (slice=N)
                └─[on success]──►
                    JT-5: lbg_jobtemplate_5_wf2_fleet_consolidated_linux_prod  (slice=1)
                          (push + PRE + POST + COMPARE + cleanup + publish)
```

Steps in Visualizer:
1. Start → Add node → JT-4 (fleet POST) → Save
2. Hover JT-4 → `+` → On Success → JT-5 (consolidate) → Save
3. Save workflow

---

## 7. Engineer Workflow — 2 actions only (unchanged)

**BEFORE maintenance window:**
```
Launch: lbg_workflow_healthcheck_wf1_pre-maintenance_linux_prod
Survey: Enter CHG number (e.g. CHG0123456)

Tower runs automatically:
  JT-1 (setup — slice=1)
    → on success →
  JT-2 (PRE fleet checks — slice=N, parallel)
    → on success →
  JT-3 (push ALL CSVs to central + PRE report + publish — slice=1)
```

**AFTER maintenance window:**
```
Launch: lbg_workflow_healthcheck_post-maintenance_linux_prod
Survey: Enter SAME CHG number

Tower runs automatically:
  JT-4 (POST fleet checks — slice=N, parallel)
    → on success →
  JT-5 (push ALL CSVs to central + COMPARE report + cleanup + publish — slice=1)
```

---

## 8. Data flow (v6)

```
BEFORE MAINTENANCE
──────────────────
Engineer launches WT-1 → enters CHG0123456

  JT-1 (wf1_setup.yml — slice=1):
    → SOCKS tunnel
    → Tower scratch/CHG0123456/ created (clean)
    → central:/tmp/all_pre_post_reports/CHG0123456/ created
    → central:/tmp/consolidated_reports/CHG0123456/ created

  JT-2 (wf1_fleet.yml — slice=N, parallel):
    → SOCKS tunnel (per slice)
    → PRE health check: 95 checks per server
    → pre_HOST_TS.csv fetched flat to Tower scratch/CHG0123456/
    → [ALL slices complete before JT-3 starts — Tower guarantee]

  JT-3 (wf1_consolidate.yml — slice=1):
    → SOCKS tunnel
    → ★ Push: ALL pre_*.csv from Tower scratch → central  ← safe, complete
    → Consolidated PRE report generated on central
    → PRE report published to Apache
    ✓ http://apptuv9704/healthcheck-reports/CHG0123456/

AFTER MAINTENANCE
─────────────────
Engineer launches WT-2 → enters CHG0123456

  JT-4 (wf2_fleet.yml — slice=N, parallel):
    → SOCKS tunnel (per slice)
    → POST health check: 95 checks per server
    → post_HOST_TS.csv fetched flat to Tower scratch/CHG0123456/
    → [ALL slices complete before JT-5 starts — Tower guarantee]

  JT-5 (wf2_consolidate.yml — slice=1):
    → SOCKS tunnel
    → ★ Push: ALL post_*.csv from Tower scratch → central  ← safe, complete
    → central now has pre_*.csv + post_*.csv for all servers
    → Consolidated PRE report re-generated
    → Consolidated POST report generated
    → ★ Consolidated COMPARE report generated        ← main deliverable
    → Age-based cleanup (ZIP >30 days, keep 6 ZIPs)
    → All 3 reports published to Apache
    ✓ http://apptuv9704/healthcheck-reports/CHG0123456/
```

---

## 9. Retention policy (unchanged)

| Location | Content | Retention | Cleared by |
|----------|---------|-----------|------------|
| Tower scratch `CHG*/` | Transit CSVs | 1 day | Next WF1 JT-1 run |
| Central indir `CHG*/` | Live pre+post CSVs | 30 days | JT-5 Play 6 (age-based ZIP) |
| Central outdir `CHG*/` | HTML+CSV reports | 30 days | JT-5 Play 6 |
| Central archive | ZIP files | Last 6 ZIPs | JT-5 Play 6 (trims oldest) |

---

## 10. push_csvs_to_central role — guard behaviour

The role now includes two explicit count guards:

**Pre-flight (before copy):**
```
PUSH | Pre-flight — count CSVs in Tower scratch for CHG0123456
PUSH | Pre-flight — 109 CSV(s) ready in Tower scratch
```
Fails with a clear message if scratch is empty — surfaces fleet
check failures immediately before attempting a pointless push.

**Post-push (after copy):**
```
PUSH | Post-push — 109 CSV(s) confirmed on central
PUSH | SUCCESS: 109 CSV(s) confirmed in /tmp/all_pre_post_reports/CHG0123456/
```
Fails if zero files landed on central — catches permission errors,
disk space issues, or SOCKS tunnel drops during the transfer.

The success message also tells engineers exactly how many servers
will appear in the consolidated report before the script runs.

---

## 11. Tidy-up — old Job Templates to retire

Once v6 workflows are tested end-to-end:

| Old template | Replaced by |
|---|---|
| `unix_bau_hc_step1_creating_dir_on_tower_central_server` | JT-1 inside WT-1 |
| `unix_bau_hc_step2_pre_maintenance_checks` | JT-2 inside WT-1 |
| `unix_bau_hc_step3_post_maintenance_checks` | JT-4 inside WT-2 |
| `unix_bau_hc_step4_create_consolidate_report_central_server` | JT-5 inside WT-2 |

Do not delete until v6 workflows have been validated with a real CHG number.

---

## 12. Quick reference card

| Action | What to do |
|--------|------------|
| Before maintenance | Launch WT-1 → enter CHG number |
| After maintenance | Launch WT-2 → enter SAME CHG number |
| Find COMPARE report | `http://apptuv9704/healthcheck-reports/CHGxxxxxx/` |
| Re-run WF2 same window | Safe — relaunch with same CHG, all CSVs on central are overwritten with latest |
| Change fleet size | Update Forks + Job Slicing on JT-2 and JT-4 together (always match) |
| JT-3 and JT-5 slicing | Always 1 — never change regardless of fleet size |
| Extend live retention | `central_retain_days` in `group_vars/all.yml` |
| Keep more ZIP history | `archive_keep_count` in `group_vars/all.yml` |
| Push failed — scratch empty | Check JT-2/JT-4 fleet job logs — all hosts likely failed |
| Push failed — central count 0 | Check SOCKS tunnel, disk space, permissions on central |
