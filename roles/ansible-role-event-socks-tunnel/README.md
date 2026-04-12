# ansible-role-event-socks-tunnel

This role is vendored from the internal GitHub repository.

**Source:**
```
https://githubprod.ibmsl.cloud.group/ventusprod/ansible-role-event-socks-tunnel.git
```

**To clone/update:**
```bash
git clone https://githubprod.ibmsl.cloud.group/ventusprod/ansible-role-event-socks-tunnel.git \
          roles/ansible-role-event-socks-tunnel
```

**Usage in playbooks:**
```yaml
- hosts: localhost
  connection: local
  gather_facts: false
  become: false
  vars:
    acc_id:         "{{ blueid_shortcode }}"
    transaction_id: "{{ tower_job_id }}"
  roles:
    - role: ansible-role-event-socks-tunnel
```

See `roles/requirements.yml` for the full source URL and version.
