
## How to Update Server List(Inventory) On GitHub & SYNC Ansible Inventory (GUI Guide)

## SECTION 1 — Updating `activity_servers.ini` on GitHub (Using GUI)

### Step 1: Log in to GitHub
1. Open your browser.
2. Go to the GitHub Enterprise URL:
   
      https://githubprod.ibmsl.cloud.group/ventusprod/unix_bau_fleet_rhel_healthchecks/blob/main/inventory/activity_servers.ini
4. Log in with work credentials.

### Step 2: Open the Repository
Navigate to:
```
unix_bau_fleet_rhel_healthchecks
```

### Step 3: Go to the Inventory Folder
Open folder:
```
inventory
```
Then open:
```
activity_servers.ini
```

### Step 4: Edit the File
Click the **pencil (edit)** icon.

### Step 5: Modify Server List
Add/remove/update servers.

### Step 6: Commit the Changes
Provide a commit message → Click **Commit changes**.

### Step 7: Pull the Request
Provide a commit message → Click **Submit**.

### Step 8: Share link with shift team member from HTTP address bar to approve committed Changes
Shift member has to click **Add Review** → Click **Review** → Add comment with ticket reference → Select **Approve** → Click **Submit**

### Step 9: Once commit request approved, proceed with merging changes.
click **Merge**  →  click **Confirm Merge**

Here you finished updating/modifying inventory on GitHub. Now go over to Ansible Tower and follow SECTION 2 steps.

---

## SECTION 2 — Syncing in Ansible Tower (GUI)

### Step 1: Log into Ansible Tower
Access the Tower URL and log in - https://ansible-tower-web-svc-tower.apps.ocplive01.ibmsl.cloud.group/#/projects/5249/details

### Step 2: Sync Project
Go to **Projects** → open:
```
lbg_project_unixbau_fleet_rhel_health_checks
```
Click **Sync** → Wait for **Successful**.

### Step 3: Sync Inventory
Go to **Inventories** → open:
```
lbg_inventory_unixbau-healthcheck_linux_prod
```
Click **Sources** → Sync.

### Step 4: Verify Host List
Open **Hosts** tab → confirm updated servers.
