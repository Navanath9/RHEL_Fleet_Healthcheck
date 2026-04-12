#!/bin/sh
# -*- coding: utf-8 -*-
#
# rhel_pre_post_compare_checks - RHEL Pre/Post/Compare Health Check Script
# Date: 05/03/2026
# Version: 1.0
# Developed By: Navanath Dhavale (Unix)
#
# Polyglot: shell finds Python interpreter; Python ignores shell lines via : trick.
''':'  # shell no-op (: cmd); Python opens triple-quoted string
_RHEL_PYEXEC=""
for _p in /usr/bin/python3.9 /usr/bin/python3.6 /usr/bin/python3 \
          /usr/bin/python2.7 /usr/bin/python2.6 /usr/bin/python2 \
          /usr/bin/python /usr/local/bin/python3 /usr/local/bin/python; do
    if [ -x "$_p" ]; then _RHEL_PYEXEC="$_p"; break; fi
done
if [ -z "$_RHEL_PYEXEC" ]; then
    echo "[ERROR] No Python found. Tried python3.9/3.6/3/2.7/2.6/2." >&2
    echo "[ERROR] Install with: yum install python3  OR  yum install python" >&2
    exit 1
fi
exec "$_RHEL_PYEXEC" "$0" "$@"
'''
from __future__ import print_function
# End of polyglot header
 
import csv
import glob
import io
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
 
# ---------------------------------------------------------------------------
# Python version detection
# ---------------------------------------------------------------------------
PY2 = sys.version_info[0] == 2
PY_STR = '%d.%d' % (sys.version_info[0], sys.version_info[1])
 
# Python 2/3 compatibility for unicode type
if PY2:
    unicode_type = unicode
else:
    unicode_type = str
 
# ---------------------------------------------------------------------------
# ANSI colours  (auto-disabled when stdout is not a tty)
# ---------------------------------------------------------------------------
if sys.stdout.isatty():
    RST  = '\033[0m'
    BOLD = '\033[1m'
    DIM  = '\033[2m'
    GRN  = '\033[0;32m'
    YLW  = '\033[1;33m'
    RED  = '\033[0;31m'
    CYN  = '\033[0;36m'
else:
    RST = BOLD = DIM = GRN = YLW = RED = CYN = ''
 
VERSION = '1.0'
OUTDIR  = '/tmp/prepostchecks'

"""
rhel_pre_post_compare_checks.py  -  RHEL Pre/Post Change-Window Health Checks
=====================================================================
Single script that runs all health checks, writes the CSV report,
and generates a self-contained HTML report.  Exact functional
equivalent of rhel_pre_post_compare_checks_v1.sh.

USAGE
-----
  python rhel_pre_post_compare_checks.py pre
  python rhel_pre_post_compare_checks.py post
  python rhel_pre_post_compare_checks.py compare
  python rhel_pre_post_compare_checks.py compare /tmp/prepostchecks/pre_<host>_<TS>.csv \\
                                         /tmp/prepostchecks/post_<host>_<TS>.csv

OUTPUT (in /tmp/prepostchecks/)
------
  pre_<host>_<TS>.csv  +  pre_<host>_<TS>_report.html
  post_<host>_<TS>.csv +  post_<host>_<TS>_report.html
  compare_<host>_<TS>.csv + compare_<host>_<TS>_report.html

PYTHON COMPATIBILITY  (RHEL 6=2.6, RHEL 7=2.7, RHEL 8/9=3.6+)
----------------------------------------------------------------
  No f-strings          (3.6+ only)  -> % and .format() used throughout
  No str.removesuffix   (3.9+ only)  -> manual [:-4] slice
  No html.escape        (3.2+ only)  -> own html_esc() function
  No collections.Counter(2.7+ only)  -> own count_by() dict
  No open(encoding=)    (Py3  only)  -> io.open() everywhere
  No open(newline=)     (Py3  only)  -> per-version branching in csv_open_write
  No {0} gaps in format (2.7+ only)  -> always explicit {0},{1},...
  print() via __future__.print_function for Py2
"""
 
# ---------------------------------------------------------------------------
# COMPAT HELPERS
# ---------------------------------------------------------------------------
 
def html_esc(s):
    """HTML-escape.  Replaces html.escape() which is Py3.2+ only.
    Always returns unicode to avoid ASCII encoding errors in Python 2.7."""
    if s is None:
        return u''
    # Ensure we're working with unicode in Python 2
    if PY2:
        if isinstance(s, bytes):
            s = s.decode('utf-8', 'replace')
        elif not isinstance(s, unicode_type):
            s = unicode_type(s)
    # Now perform HTML escaping
    s = s.replace('&', '&amp;')
    s = s.replace('<', '&lt;')
    s = s.replace('>', '&gt;')
    s = s.replace('"', '&quot;')
    s = s.replace("'", '&#39;')
    return s
 
 
def count_by(iterable):
    """Frequency counter.  Replaces collections.Counter (Py2.7+ only)."""
    d = {}
    for item in iterable:
        d[item] = d.get(item, 0) + 1
    return d
 
 
def open_utf8_r(path):
    """UTF-8 file read, works on Py2.6+ and Py3."""
    return io.open(path, mode='r', encoding='utf-8', errors='replace')
 
 
def open_utf8_w(path):
    """UTF-8 file write, works on Py2.6+ and Py3."""
    return io.open(path, mode='w', encoding='utf-8')
 
 
def csv_open_write(path):
    """
    Open a file for csv.writer in a way that works on Py2 and Py3.
    Py3 needs newline='' to prevent double-CR on Windows;
    Py2 needs binary mode 'b' for the same reason.
    """
    if PY2:
        return open(path, 'wb')
    return io.open(path, mode='w', newline='', encoding='utf-8')
 
 
def csv_open_read(path):
    """Open a CSV file for csv.DictReader on Py2 and Py3."""
    if PY2:
        return open(path, 'rb')
    return io.open(path, mode='r', newline='', encoding='utf-8', errors='replace')
 
 
def strip_csv(name):
    """Remove .csv suffix without str.removesuffix() (Py3.9+ only)."""
    if name.endswith('.csv'):
        return name[:-4]
    return name
 
 
def set_permissions(path, mode=0o755):
    """Set file/directory permissions to 755 (rwxr-xr-x).
    Works on both Python 2 and 3. Silently continues if it fails."""
    try:
        os.chmod(path, mode)
    except Exception:
        # If we can't set permissions (e.g., not owner), continue anyway
        pass
 
 
def to_str(v):
    """Decode bytes to str on Py2; pass through on Py3."""
    if PY2 and isinstance(v, bytes):
        return v.decode('utf-8', 'replace')
    return v if v is not None else ''
 
 
def u(s):
    """Ensure string is unicode in Python 2, str in Python 3.
    Use this for all HTML template strings to avoid ASCII encoding errors."""
    if PY2:
        if isinstance(s, bytes):
            return s.decode('utf-8', 'replace')
        elif isinstance(s, unicode_type):
            return s
        else:
            return unicode_type(s)
    return s if s is not None else ''
 
 
def uformat(template, **kwargs):
    """Safe .format() that handles Python 2.7 unicode.
    Ensures template is unicode, and all args are unicode."""
    if PY2:
        # Ensure template is unicode
        if isinstance(template, bytes):
            template = template.decode('utf-8', 'replace')
        # Ensure all kwargs values are unicode
        unicode_kwargs = {}
        for k, v in kwargs.items():
            if isinstance(v, bytes):
                unicode_kwargs[k] = v.decode('utf-8', 'replace')
            elif not isinstance(v, unicode_type) and v is not None:
                unicode_kwargs[k] = unicode_type(v)
            else:
                unicode_kwargs[k] = v
        return template.format(**unicode_kwargs)
    else:
        return template.format(**kwargs)
 
 
# ---------------------------------------------------------------------------
# LOGGING
# ---------------------------------------------------------------------------
STEP       = [0]
TOTAL_STEPS = 95
 
 
def log_info(msg):
    print('%s[INFO]%s  %s' % (CYN, RST, msg))
 
 
def log_ok(msg):
    print('%s[OK]%s    %s' % (GRN, RST, msg))
 
 
def log_warn(msg):
    print('%s[WARN]%s  %s' % (YLW, RST, msg))
 
 
def log_error(msg):
    sys.stderr.write('%s[ERROR]%s %s\n' % (RED, RST, msg))
 
 
def log_step(msg):
    print('%s>>> %s%s' % (BOLD, msg, RST))
 
 
def progress(msg):
    STEP[0] += 1
    print('%s  [%3d/%d] %s%s' % (DIM, STEP[0], TOTAL_STEPS, msg, RST))
 
 
# ---------------------------------------------------------------------------
# BINARY / TOOL DETECTION
# ---------------------------------------------------------------------------
 
def have_bin(name):
    """Return True if `name` is on PATH."""
    for d in os.environ.get('PATH', '').split(os.pathsep):
        full = os.path.join(d, name)
        if os.path.isfile(full) and os.access(full, os.X_OK):
            return True
    return False
 
 
# ---------------------------------------------------------------------------
# COMMAND RUNNER
# ---------------------------------------------------------------------------
 
def run_cmd(cmd):
    """
    Run a shell command string.
    Returns (output_str, returncode).
    Merges stderr into stdout (same as bash 2>&1).
    Works on Py2 and Py3: subprocess always returns bytes from communicate();
    we decode explicitly rather than relying on text= (Py3.7+) or universal_newlines.
    """
    try:
        proc = subprocess.Popen(
            cmd,
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        out_bytes, _ = proc.communicate()
        rc = proc.returncode
        # out_bytes is always bytes on both Py2 and Py3 when using PIPE
        if isinstance(out_bytes, bytes):
            out_str = out_bytes.decode('utf-8', 'replace')
        else:
            out_str = out_bytes or ''
        return out_str.rstrip('\n'), rc
    except Exception as exc:
        return 'ERROR running command: %s' % exc, 1
 
 
# ---------------------------------------------------------------------------
# CSV WRITING
# ---------------------------------------------------------------------------
 
PREPOST_FIELDS = [
    'report_time', 'host', 'section', 'parameter',
    'severity_score', 'status', 'command', 'output',
]
 
COMPARE_FIELDS = [
    'report_time', 'host', 'pre_file', 'post_file',
    'section', 'parameter',
    'pre_score', 'pre_status', 'post_score', 'post_status',
    'change', 'command', 'pre_output', 'post_output',
]
 
STATUS_SCORE = {'OK': '0', 'INFO': '1', 'WARN': '2', 'CRIT': '3'}
 
 
def make_writer(fh, fields):
    """Return a csv.DictWriter configured for pipe-delimited RFC-4180 output."""
    if PY2:
        # Python 2.6/2.7: csv module works with byte strings
        fields_bytes = []
        for f in fields:
            if isinstance(f, unicode_type):
                fields_bytes.append(f.encode('utf-8'))
            else:
                fields_bytes.append(f)
        w = csv.DictWriter(
            fh,
            fieldnames=fields_bytes,
            delimiter=b'|',
            quotechar=b'"',
            quoting=csv.QUOTE_ALL,
            lineterminator='\n',
        )
    else:
        w = csv.DictWriter(
            fh,
            fieldnames=fields,
            delimiter='|',
            quotechar='"',
            quoting=csv.QUOTE_ALL,
            lineterminator='\n',
        )
    return w
 
 
def write_csv_header(fh, fields):
    """Write CSV header row. Py2.6 doesn't have DictWriter.writeheader()."""
    if PY2:
        # Python 2: write bytes
        quoted_fields = []
        for f in fields:
            if isinstance(f, unicode_type):
                quoted_fields.append(b'"%s"' % f.encode('utf-8'))
            else:
                quoted_fields.append(b'"%s"' % f)
        header_row = b'|'.join(quoted_fields)
        fh.write(header_row + b'\n')
    else:
        # Python 3: write str
        header_row = '|'.join('"%s"' % f for f in fields)
        fh.write(header_row + '\n')
 
 
class CsvReport(object):
    """Accumulates rows in memory; flushes to disk when done."""
 
    def __init__(self, path, fields):
        self.path   = path
        self.fields = fields
        self.rows   = []
 
    def add(self, row):
        self.rows.append(row)
 
    def flush(self):
        with csv_open_write(self.path) as fh:
            write_csv_header(fh, self.fields)
            w = make_writer(fh, self.fields)
            for row in self.rows:
                if PY2:
                    # Python 2: convert all values to UTF-8 bytes
                    row_bytes = {}
                    for k in self.fields:
                        v = row.get(k, '')
                        # Convert field name to bytes
                        if isinstance(k, unicode_type):
                            k_bytes = k.encode('utf-8')
                        else:
                            k_bytes = k
                        # Convert value to bytes
                        if isinstance(v, unicode_type):
                            row_bytes[k_bytes] = v.encode('utf-8')
                        elif isinstance(v, str):
                            row_bytes[k_bytes] = v
                        else:
                            row_bytes[k_bytes] = str(v)
                    w.writerow(row_bytes)
                else:
                    # Python 3: ensure all str
                    row_str = {}
                    for k in self.fields:
                        row_str[k] = to_str(row.get(k, ''))
                    w.writerow(row_str)
        
        # Set file permissions to 755
        set_permissions(self.path)
 
 
# ---------------------------------------------------------------------------
# RECORD HELPERS  (mirror shell: record_cmd / record_na / record_eval)
# ---------------------------------------------------------------------------
 
class Recorder(object):
    """
    Wraps a CsvReport and provides record_cmd / record_na / record_eval
    helpers that match the shell script behaviour exactly.
    """
 
    def __init__(self, csv_report, ts, host):
        self.csv  = csv_report
        self.ts   = ts
        self.host = host
 
    def _write(self, section, parameter, status, command, output):
        score = STATUS_SCORE.get(status, '1')
        self.csv.add({
            'report_time':    self.ts,
            'host':           self.host,
            'section':        section,
            'parameter':      parameter,
            'severity_score': score,
            'status':         status,
            'command':        command,
            'output':         output,
        })
 
    def record_cmd(self, section, parameter, cmd):
        """Run cmd; decide OK/WARN/INFO; write row."""
        progress('%s / %s' % (section, parameter))
        out, rc = run_cmd(cmd)
        if rc != 0:
            msg = out if out else 'N/A - command returned non-zero exit (rc=%d) with no output' % rc
            self._write(section, parameter, 'WARN', cmd, msg)
        elif not out.strip():
            self._write(section, parameter, 'INFO', cmd, 'N/A - none found / not configured / empty state')
        else:
            self._write(section, parameter, 'INFO', cmd, out)
 
    def record_na(self, section, parameter, reason):
        """Record an N/A row (tool not installed, not applicable, etc.)."""
        progress('%s / %s (N/A)' % (section, parameter))
        self._write(section, parameter, 'INFO', 'N/A', 'N/A - %s' % reason)
 
    def record_eval(self, section, parameter, status, cmd, output):
        """Record a row where caller already decided status and output."""
        progress('%s / %s [%s]' % (section, parameter, status))
        self._write(section, parameter, status, cmd, output or 'N/A - none found')
 
    def record_if_have(self, section, parameter, binary, cmd):
        """Run cmd only if binary is on PATH; otherwise record N/A."""
        if have_bin(binary):
            self.record_cmd(section, parameter, cmd)
        else:
            self.record_na(section, parameter, "'%s' not installed / not in PATH" % binary)
 
 
# ---------------------------------------------------------------------------
# ALL HEALTH CHECKS  (mirrors do_prepost() in the shell script exactly)
# ---------------------------------------------------------------------------
 
def do_prepost(mode, ts, host):
    outfile = os.path.join(OUTDIR, '%s_%s_%s.csv' % (mode, host, ts))
    csv_rep = CsvReport(outfile, PREPOST_FIELDS)
    rec     = Recorder(csv_rep, ts, host)
 
    print()
    log_step('Starting %s checks - host: %s' % (mode.upper(), host))
    print('  %sOutput:%s %s' % (BOLD, RST, outfile))
    print()
 
    # ── SYSTEM ───────────────────────────────────────────────────────────────
    log_info('SYSTEM')
    rec.record_cmd('SYSTEM', 'Hostname',
                   'hostname -f 2>/dev/null || hostname')
    rec.record_cmd('SYSTEM', 'Uptime',
                   'uptime -p 2>/dev/null || uptime')
    rec.record_cmd('SYSTEM', 'OS Release',
                   'cat /etc/redhat-release 2>/dev/null || uname -a')
    rec.record_cmd('SYSTEM', 'Kernel',
                   'uname -r')
    rec.record_cmd('SYSTEM', 'Last reboot',
                   'who -b 2>/dev/null || last reboot | head -5 || true')
    if have_bin('dmidecode'):
        rec.record_cmd('SYSTEM', 'Virtualization',
                       'dmidecode -s system-product-name 2>/dev/null || true')
    else:
        rec.record_cmd('SYSTEM', 'Virtualization',
                       "grep -Ei 'hypervisor|vmware|kvm|xen' /proc/cpuinfo 2>/dev/null | head -5 || true")
    if have_bin('dmidecode') and os.geteuid() == 0:
        rec.record_cmd('SYSTEM', 'Manufacturer',
                       'dmidecode -s system-manufacturer 2>/dev/null || true')
        rec.record_cmd('SYSTEM', 'Serial',
                       'dmidecode -s system-serial-number 2>/dev/null || true')
    else:
        rec.record_na('SYSTEM', 'Manufacturer', 'dmidecode not available or not root')
        rec.record_na('SYSTEM', 'Serial',       'dmidecode not available or not root')
 
    # ── FILESYSTEMS ──────────────────────────────────────────────────────────
    log_info('FILESYSTEMS')
    rec.record_cmd('FILESYSTEMS', 'All mounted filesystems',     'mount')
    rec.record_cmd('FILESYSTEMS', 'Filesystem usage (df -hP)',
                   '/bin/df -hP 2>/dev/null || /bin/df -h 2>/dev/null || df -h')
    rec.record_cmd('FILESYSTEMS', 'Inode utilization (df -Pi)',
                   '/bin/df -iP 2>/dev/null || /bin/df -i 2>/dev/null || df -i')
    rec.record_cmd('FILESYSTEMS', 'fstab entries (xfs/ext*)',
                   r"awk '$0 !~ /^#/ && NF>=4 && $3 ~ /^(xfs|ext4|ext3)$/ {print $2, $3, $4}'"
                   r" /etc/fstab 2>/dev/null || true")
 
    # fstab vs mounts check
    fstab_mps_out, _ = run_cmd(
        r"awk '$0 !~ /^#/ && NF>=4 && $3 ~ /^(xfs|ext4|ext3)$/ && $4 !~ /noauto/ {print $2}'"
        r" /etc/fstab 2>/dev/null"
    )
    fstab_mps = [l.strip() for l in fstab_mps_out.splitlines() if l.strip()]
    if not fstab_mps:
        rec.record_na('FILESYSTEMS', 'fstab entries mounted', 'no applicable fstab entries found')
    else:
        mounts_out, _ = run_cmd("awk '{print $2}' /proc/mounts 2>/dev/null")
        mounted = set(mounts_out.splitlines())
        missing = [mp for mp in fstab_mps if mp not in mounted]
        if missing:
            rec.record_eval('FILESYSTEMS', 'fstab entries mounted', 'WARN',
                            'awk /etc/fstab+/proc/mounts',
                            'Missing:\n' + '\n'.join(missing))
        else:
            rec.record_eval('FILESYSTEMS', 'fstab entries mounted', 'OK',
                            'awk /etc/fstab+/proc/mounts',
                            'All applicable fstab filesystems are mounted')
 
    # Filesystem usage >= 90% — absolute paths, POSIX printf, RHEL6-9 safe
    _df90_cmd = (
        '/bin/df -hP 2>/dev/null'
        ' | /bin/awk \'NR>1 && $1 !~ /^(tmpfs|devtmpfs)$/'
        ' { gsub(/%/,"",$5); if ($5+0>=90) printf "%s%% --- %s\\n",$5,$NF }\''
    )
    warn90_out, _ = run_cmd(_df90_cmd)
    if warn90_out.strip():
        rec.record_eval('FILESYSTEMS', 'Filesystem usage >=90%', 'WARN',
                        'df -hP | awk ...', warn90_out)
    else:
        rec.record_eval('FILESYSTEMS', 'Filesystem usage >=90%', 'OK',
                        'df -hP | awk ...', 'No filesystems at or above 90% usage')
 
    # Read-only mounts
    ro_out, _ = run_cmd(
        r"awk '$3 ~ /^(xfs|ext4|ext3)$/ && $4 ~ /(^|,)ro(,|$)/ {print $2, $4}'"
        r" /proc/mounts | grep -v '/opt/sentinelone/rpm_mount' 2>/dev/null || true"
    )
    if ro_out.strip():
        rec.record_eval('FILESYSTEMS', 'Read-only mounts', 'CRIT',
                        'awk /proc/mounts', ro_out)
    else:
        rec.record_eval('FILESYSTEMS', 'Read-only mounts', 'OK',
                        'awk /proc/mounts', 'No unexpected read-only mounts found')
 
    rec.record_if_have('FILESYSTEMS', 'Volume Group Consistency', 'vgck',
                       'vgck -v 2>/dev/null || true')
    rec.record_cmd('FILESYSTEMS', 'LVM lock files',
                   "find /var/lock/lvm -type f -ls 2>/dev/null || echo 'No LVM locks present'")
    rec.record_if_have('FILESYSTEMS', 'LVM VGs (vgs)', 'vgs',
                       'vgs -o vg_name,vg_attr,vg_size,vg_free --units g 2>/dev/null || vgs')
    rec.record_if_have('FILESYSTEMS', 'LVM LVs (lvs)', 'lvs',
                       'lvs -a -o vg_name,lv_name,lv_attr,lv_size,data_percent,metadata_percent'
                       ' --units g 2>/dev/null || lvs -a')
    rec.record_if_have('FILESYSTEMS', 'LVM PVs (pvs)', 'pvs',
                       'pvs -o pv_name,vg_name,pv_attr,pv_size,pv_free --units g 2>/dev/null || pvs')
 
    # NFS mounts inventory — simple awk on /proc/mounts, no quoting issues, RHEL6-9
    # NFS mounts inventory — mountpoint, source, fstype
    rec.record_cmd('FILESYSTEMS', 'NFS mounts inventory',
                   "awk '$3 ~ /^nfs/ {print $2 \" <- \" $1 \" (\" $3 \")\"}'"
                   " /proc/mounts 2>/dev/null || true")
 
    # CIFS/SMB mounts inventory — mountpoint, UNC path, and key mount options
    rec.record_cmd('FILESYSTEMS', 'CIFS/SMB mounts inventory',
                   "awk '$3==\"cifs\" { split($4,o,\",\"); kv=\"\";"
                   " for(i in o) if(o[i]~/^(vers|sec|domain|uid|gid)=/) kv=kv(kv==\"\"?\"\":\" \")o[i];"
                   " print $2 \" <- \" $1 \"  [\" kv \"]\"'"
                   " /proc/mounts 2>/dev/null || true")
 
    # ── CIFS/SMB accessibility (ls -ltr) ──────────────────────────────────
    # Runs ls -ltr on every CIFS mount inside a hard 5-second timeout.
    # ls -ltr calls opendir()+readdir() against the server — a real round-trip
    # that proves share contents are readable. A stale CIFS mount blocks
    # indefinitely in the kernel CIFS driver, so the timeout is mandatory.
    # OK   — ls -ltr completed within timeout on ALL mounts
    # WARN — ls returned non-zero (permission denied / share removed)
    # CRIT — ls timed out (server unreachable / stale handle)
 
    def _run_with_timeout(cmd, secs):
        """Hard wall-clock timeout via daemon thread. Py2.6/2.7/3.x compatible.
        Returns (output_str, returncode). rc=124 on timeout (GNU timeout convention)."""
        result = {'out': '', 'rc': -1}
        def _target():
            try:
                proc = subprocess.Popen(cmd, shell=True,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                ob, _ = proc.communicate()
                result['rc'] = proc.returncode
                result['out'] = ob.decode('utf-8', 'replace').rstrip('\n') if isinstance(ob, bytes) else (ob or '').rstrip('\n')
            except Exception as exc:
                result['out'] = 'ERROR: %s' % exc; result['rc'] = 1
        t = threading.Thread(target=_target)
        t.daemon = True; t.start(); t.join(secs)
        if t.is_alive():
            return 'TIMED OUT after %ds — mount is hung/unreachable' % secs, 124
        return result['out'], result['rc']
 
    def _parse_lsltr(raw_output):
        """Summarise ls -ltr output as 'N items  |  newest: <date> <name>'."""
        lines   = [l for l in raw_output.splitlines() if l.strip()]
        content = [l for l in lines if not l.startswith('total ')]
        if not content: return '0 items (empty directory)'
        newest = content[-1]  # ls -ltr: oldest first, newest last
        p = newest.split(None, 8)
        ns = ('%s %s %s  %s' % (p[5], p[6], p[7], p[8]) if len(p) >= 9
              else ' '.join(p[5:]) if len(p) >= 6 else newest.strip())
        lbl = '1 item' if len(content) == 1 else '%d items' % len(content)
        return '%s  |  newest: %s' % (lbl, ns)
 
    # ── CIFS/SMB accessibility ─────────────────────────────────────────────
    # Validates each CIFS mount is genuinely accessible by running ls -ltr
    # against the actual mountpoint.  ls -ltr calls opendir()+readdir() via
    # the kernel CIFS driver — a real network round-trip to the SMB server.
    # This is the only reliable way to detect stale/hung CIFS mounts because
    # /proc/mounts shows the mount regardless of server reachability.
    #
    # Timeout strategy (defence-in-depth):
    #   PRIMARY:  'timeout 5 ls -ltr <mp>' — GNU coreutils 'timeout' sends
    #             SIGTERM then SIGKILL; the subprocess IS killed on expiry.
    #             Available on RHEL 5+ (coreutils package).
    #   FALLBACK: threading.Thread join() — used if 'timeout' binary absent.
    #             Note: thread returns but subprocess may linger; safe for
    #             read-only ls but cannot guarantee process cleanup.
    #
    # Output format per mount:
    #   OK    /mnt/share  <- //server/share  [vers=3.0 sec=ntlm]
    #         VALIDATED: ls completed  |  5 items  |  newest: Jan 15 10:30  file
    #   WARN  /mnt/share  <- //server/share  [vers=3.0]
    #         PERMISSION/SHARE ERROR (rc=13) — Permission denied
    #   CRIT  /mnt/share  <- //server/share
    #         HUNG — ls -ltr timed out after 5s (server unreachable or stale mount)
    #
    # Status: CRIT > WARN > OK
 
    # Collect CIFS mounts: mountpoint, UNC source, key mount options
    cifs_raw, _ = run_cmd(
        "awk '$3==\"cifs\" {print $2, $1, $4}'"
        " /proc/mounts 2>/dev/null")
    cifs_entries = [l.strip() for l in cifs_raw.splitlines() if l.strip()]
    if not cifs_entries:
        rec.record_na('FILESYSTEMS', 'CIFS/SMB accessibility (ls -ltr)',
                      'no CIFS mounts found in /proc/mounts')
    else:
        CIFS_TIMEOUT = 5
        _has_timeout_bin = have_bin('timeout')
 
        def _cifs_ls(mp, secs):
            """Run ls -ltr on mp with hard timeout. Returns (output, rc)."""
            if _has_timeout_bin:
                # Primary: GNU timeout — truly kills the subprocess on expiry.
                # rc 124 = timed out (timeout command convention).
                out, rc = run_cmd(
                    'timeout %d ls -ltr "%s" 2>&1' % (secs, mp))
                return out, rc
            else:
                # Fallback: threading-based soft timeout.
                return _run_with_timeout('ls -ltr "%s" 2>&1' % mp, secs)
 
        def _extract_cifs_opts(opts_field):
            """Extract key mount options from /proc/mounts options column."""
            want = ('vers', 'sec', 'domain', 'uid', 'gid', 'cache')
            parts = opts_field.split(',')
            selected = [p for p in parts if any(p.startswith(k+'=') for k in want)]
            return ('[%s]' % '  '.join(selected)) if selected else ''
 
        cifs_out = []; any_crit = False; any_warn = False
        for entry in cifs_entries:
            pts     = entry.split(None, 2)
            mp      = pts[0]
            src_dev = pts[1] if len(pts) > 1 else '(unknown)'
            opts    = _extract_cifs_opts(pts[2]) if len(pts) > 2 else ''
            hdr     = '%-35s  <- %s  %s' % (mp, src_dev, opts)
 
            ls_out, ls_rc = _cifs_ls(mp, CIFS_TIMEOUT)
 
            if ls_rc == 0:
                summary = _parse_lsltr(ls_out)
                cifs_out.append(
                    'OK    %s\n'
                    '      VALIDATED: ls completed  |  %s' % (hdr, summary))
            elif ls_rc == 124:
                cifs_out.append(
                    'CRIT  %s\n'
                    '      HUNG — ls -ltr timed out after %ds'
                    ' (server unreachable or stale mount)' % (hdr, CIFS_TIMEOUT))
                any_crit = True
            else:
                err = (ls_out.strip() or 'rc=%d' % ls_rc)[:120]
                cifs_out.append(
                    'WARN  %s\n'
                    '      PERMISSION/SHARE ERROR (rc=%d) — %s' % (hdr, ls_rc, err))
                any_warn = True
 
        cifs_st = 'CRIT' if any_crit else ('WARN' if any_warn else 'OK')
        rec.record_eval('FILESYSTEMS', 'CIFS/SMB accessibility (ls -ltr)', cifs_st,
                        'timeout %d ls -ltr <mountpoint>' % CIFS_TIMEOUT,
                        '\n'.join(cifs_out))
 
    # ── NFS reachability ────────────────────────────────────────────
    # CIFS handled above.  This covers NFS only (nfs, nfs4).
    # Uses 'timeout 3 stat -f' (POSIX, RHEL6+) — avoids stale-handle hangs.
    nfs_list_out, _ = run_cmd(
        "awk '$3 ~ /^nfs/ {print $2, $1, $3}' /proc/mounts 2>/dev/null")
    nfs_entries = [l.strip() for l in nfs_list_out.splitlines() if l.strip()]
    if not nfs_entries:
        rec.record_na('FILESYSTEMS', 'NFS reachability',
                      'no NFS mounts found in /proc/mounts')
    else:
        nfs_out = []; any_warn = False
        for entry in nfs_entries:
            pts    = entry.split(None, 2)
            mp     = pts[0] if pts else entry
            source = pts[1] if len(pts) > 1 else '(unknown)'
            fstype = pts[2] if len(pts) > 2 else 'nfs'
            _, rc = run_cmd('timeout 3 stat -f "%s" 2>/dev/null' % mp)
            if rc == 0:
                nfs_out.append('OK    %-35s  <- %s  (%s)' % (mp, source, fstype))
            else:
                nfs_out.append('WARN  %-35s  <- %s  (%s)\n'
                               '      not responsive / stale' % (mp, source, fstype))
                any_warn = True
        status = 'WARN' if any_warn else 'OK'
        rec.record_eval('FILESYSTEMS', 'NFS reachability', status,
                        'timeout 3 stat -f <mountpoint>', '\n'.join(nfs_out))
    # ── STORAGE ──────────────────────────────────────────────────────────────
    log_info('STORAGE')
 
    # HBA / FC port detection
    hba_lines = []
    if os.path.isdir('/sys/class/fc_host'):
        for h in sorted(glob.glob('/sys/class/fc_host/host*')):
            state = _read_sysfs(os.path.join(h, 'port_state'))
            wwpn  = _read_sysfs(os.path.join(h, 'port_name'))
            hba_lines.append('HBA_PORT:%s STATE:%s WWPN:%s' % (
                os.path.basename(h), state, wwpn))
        rec.record_eval('STORAGE', 'HBA/FC port status & WWPNs', 'INFO',
                        'sysfs /sys/class/fc_host', '\n'.join(hba_lines))
    elif os.path.isdir('/sys/class/iscsi_host'):
        for h in sorted(glob.glob('/sys/class/iscsi_host/host*')):
            hwaddr = _read_sysfs(os.path.join(h, 'hwaddress'))
            hba_lines.append('ISCSI_HOST:%s HWADDR:%s' % (os.path.basename(h), hwaddr))
        rec.record_eval('STORAGE', 'HBA/FC port status & WWPNs', 'INFO',
                        'sysfs /sys/class/iscsi_host', '\n'.join(hba_lines))
    elif os.path.isdir('/sys/class/scsi_host'):
        for h in sorted(glob.glob('/sys/class/scsi_host/host*')):
            proc_name = _read_sysfs(os.path.join(h, 'proc_name'))
            hba_lines.append('SCSI_HOST:%s PROC:%s' % (os.path.basename(h), proc_name))
        rec.record_eval('STORAGE', 'HBA/FC port status & WWPNs', 'INFO',
                        'sysfs /sys/class/scsi_host', '\n'.join(hba_lines))
    else:
        rec.record_na('STORAGE', 'HBA/FC port status & WWPNs',
                      'no FC/iSCSI/SCSI sysfs class found')
 
    rec.record_if_have('STORAGE', 'Thin-pool utilization', 'lvs',
                       "lvs -a -o vg_name,lv_name,lv_attr,lv_size,data_percent,metadata_percent"
                       r" 2>/dev/null | awk 'NR==1 || $3 ~ /t/ {print}' || true")
 
    # RAID / HW controller detection (same priority order as shell script)
    if   have_bin('storcli64'):  rec.record_cmd('STORAGE', 'Disk Status (storcli)',  'storcli64 show all')
    elif have_bin('storcli'):    rec.record_cmd('STORAGE', 'Disk Status (storcli)',  'storcli show all')
    elif have_bin('perccli64'):  rec.record_cmd('STORAGE', 'Disk Status (perccli)',  'perccli64 show all')
    elif have_bin('perccli'):    rec.record_cmd('STORAGE', 'Disk Status (perccli)',  'perccli show all')
    elif have_bin('ssacli'):     rec.record_cmd('STORAGE', 'Disk Status (ssacli)',
                                                'ssacli ctrl all show status; ssacli ctrl all show config')
    elif have_bin('hpssacli'):   rec.record_cmd('STORAGE', 'Disk Status (hpssacli)',
                                                'hpssacli ctrl all show status; hpssacli ctrl all show config')
    elif have_bin('mdadm'):      rec.record_cmd('STORAGE', 'Disk Status (mdadm)',
                                                'cat /proc/mdstat; mdadm --detail --scan 2>/dev/null || true')
    else:
        rec.record_na('STORAGE', 'Disk Status',
                      'no RAID tool found (storcli/perccli/ssacli/mdadm)')
 
    # Multipath
    if have_bin('multipath'):
        mp_out, _ = run_cmd('multipath -ll 2>/dev/null')
        if not mp_out.strip():
            rec.record_eval('STORAGE', 'Multipath status', 'INFO',
                            'multipath -ll', 'N/A - installed but no devices listed')
        elif re.search(r'failed|faulty|ghost|shaky|inactive', mp_out, re.IGNORECASE):
            rec.record_eval('STORAGE', 'Multipath status', 'WARN', 'multipath -ll', mp_out)
        else:
            rec.record_eval('STORAGE', 'Multipath status', 'OK',   'multipath -ll', mp_out)
    else:
        rec.record_na('STORAGE', 'Multipath status', 'multipath not installed')
 
    # ── CLUSTERING ───────────────────────────────────────────────────────────
    log_info('CLUSTERING')
    if os.path.isfile('/usr/sbin/vxdctl') and os.access('/usr/sbin/vxdctl', os.X_OK):
        rec.record_cmd('CLUSTERING', 'Veritas DG version',
                       '/usr/sbin/vxdctl support 2>/dev/null; /usr/sbin/vxdg list 2>/dev/null || true')
    else:
        rec.record_na('CLUSTERING', 'Veritas DG version', 'vxdctl not installed')
    if os.path.isfile('/opt/VRTS/bin/hastatus') and os.access('/opt/VRTS/bin/hastatus', os.X_OK):
        rec.record_cmd('CLUSTERING', 'VCS cluster summary',
                       '/opt/VRTS/bin/hastatus -sum 2>/dev/null || true')
        rec.record_cmd('CLUSTERING', 'VCS service groups state',
                       '/opt/VRTS/bin/hagrp -state 2>/dev/null || true')
    else:
        rec.record_na('CLUSTERING', 'VCS cluster summary',      'VCS not installed')
        rec.record_na('CLUSTERING', 'VCS service groups state', 'VCS not installed')
 
    # ── NETWORKING ───────────────────────────────────────────────────────────
    log_info('NETWORKING')
    if have_bin('ip'):
        rec.record_cmd('NETWORKING', 'IP Address & Subnet', 'ip addr show')
    else:
        rec.record_if_have('NETWORKING', 'IP Address & Subnet', 'ifconfig', '/sbin/ifconfig -a')
 
    # Default GW + DNS + ping
    if have_bin('ip'):
        gw_out, _ = run_cmd('ip route show default 2>/dev/null')
        gw = ''
        for tok in gw_out.split():
            if gw:
                break
            if tok == 'via':
                gw = ''  # next token
        # simpler parse
        m = re.search(r'via\s+(\S+)', gw_out)
        gw = m.group(1) if m else ''
        cmd_route = 'ip route show default'
    else:
        gw_out, _ = run_cmd('/sbin/route -n 2>/dev/null')
        gw = ''
        for line in gw_out.splitlines():
            if line.startswith('0.0.0.0'):
                parts = line.split()
                gw = parts[1] if len(parts) > 1 else ''
                break
        cmd_route = '/sbin/route -n'
 
    dns_out, _ = run_cmd("grep -E '^\\s*nameserver\\s+' /etc/resolv.conf 2>/dev/null || true")
    gw_sum = 'DefaultGW: %s\nDNS:\n%s' % (
        gw or 'N/A',
        dns_out if dns_out.strip() else 'N/A - no nameserver lines'
    )
    if gw:
        ping_out, ping_rc = run_cmd('ping -c 2 -W 2 %s 2>/dev/null' % gw)
        if ping_rc == 0:
            rec.record_eval('NETWORKING', 'Default route & DNS + GW ping', 'OK',
                            '%s + ping %s' % (cmd_route, gw), gw_sum + '\nGW ping: OK')
        else:
            rec.record_eval('NETWORKING', 'Default route & DNS + GW ping', 'WARN',
                            '%s + ping %s' % (cmd_route, gw), gw_sum + '\nGW ping: FAIL')
    else:
        rec.record_eval('NETWORKING', 'Default route & DNS + GW ping', 'WARN',
                        cmd_route, gw_sum + '\nGW ping: N/A (no default gateway found)')
 
    # ── Bond health ────────────────────────────────────────────────────────
    # Parses /proc/net/bonding/<bond> for each bond device and produces
    # structured output (mirrors Team health format):
    #   Bond interface / Bonding mode / Active slave / per-slave MII + speed
    # Status:
    #   CRIT — any slave MII status is 'down'
    #   WARN — any slave has link_failure_count > 0, OR active-backup has no active slave
    #   INFO — bond present but no slaves found (unconfigured)
    #   OK   — all slaves up and no failures
    # RHEL 6–9 compatible; no external tools required.
 
    def _parse_bond_file(bond_name, path):
        """
        Parse /proc/net/bonding/<bond> into a structured dict:
          { mode, active_slave, slaves: [{name, mii, speed, duplex, link_fail, role}] }
        """
        try:
            fh = open(path, 'r')
            raw = fh.read()
            fh.close()
        except Exception:
            return None
 
        info = {'mode': 'unknown', 'active_slave': '', 'slaves': []}
        cur = None
 
        for line in raw.splitlines():
            s = line.strip()
            if not s:
                continue
 
            if s.startswith('Bonding Mode:'):
                info['mode'] = s.split(':', 1)[1].strip()
 
            elif s.startswith('Currently Active Slave:'):
                info['active_slave'] = s.split(':', 1)[1].strip()
 
            elif s.startswith('Active Aggregator Info:'):
                # 802.3ad: no single active slave
                info['active_slave'] = 'N/A'
 
            elif s.startswith('Slave Interface:'):
                cur = {
                    'name':      s.split(':', 1)[1].strip(),
                    'mii':       'unknown',
                    'speed':     '',
                    'duplex':    '',
                    'link_fail': 0,
                    'role':      'slave',
                }
                info['slaves'].append(cur)
 
            elif cur is not None:
                if s.startswith('MII Status:'):
                    cur['mii'] = s.split(':', 1)[1].strip().lower()
                    # active-backup: status can be 'up' or 'up (backup)' etc.
                elif s.startswith('Speed:'):
                    cur['speed'] = s.split(':', 1)[1].strip()
                elif s.startswith('Duplex:'):
                    cur['duplex'] = s.split(':', 1)[1].strip()
                elif s.startswith('Link Failure Count:'):
                    try:
                        cur['link_fail'] = int(s.split(':', 1)[1].strip())
                    except ValueError:
                        pass
                elif s.startswith('Slave queue ID:'):
                    # end of this slave's basic fields — don't reset cur
                    pass
 
        return info
 
    def _format_bond_output(bond_name, info):
        """Produce structured human-readable output for one bond device."""
        is_lacp = any(kw in info['mode'].lower()
                       for kw in ('802.3ad', 'lacp', 'load balancing', 'balance-rr',
                                  'broadcast', 'balance-xor', 'balance-tlb', 'balance-alb'))
        is_ab   = 'active-backup' in info['mode'].lower()
 
        if is_lacp:
            ap_line = 'Active slave   : N/A (all slaves active, %s)' % (
                'LACP/802.3ad' if '802.3ad' in info['mode'].lower() else info['mode'])
        elif is_ab:
            ap_line = 'Active slave   : %s' % (info['active_slave'] or 'none')
        else:
            ap_line = 'Active slave   : %s' % (info['active_slave'] or 'N/A')
 
        # Derive duplex from first slave that has it populated
        duplex_val = ''
        for sl in info['slaves']:
            if sl.get('duplex'):
                duplex_val = sl['duplex']
                break
 
        lines = [
            'Bond interface : %s' % bond_name,
            'Bonding mode   : %s' % info['mode'],
            ap_line,
        ]
        if duplex_val:
            lines.append('Duplex         : %s' % duplex_val)
        if not info['slaves']:
            lines.append('Slaves         : none found (unconfigured bond?)')
        else:
            lines.append('Slaves         : %d configured' % len(info['slaves']))
            for sl in info['slaves']:
                mii_s   = sl['mii'].upper() if sl['mii'] != 'unknown' else 'UNKNOWN'
                spd     = ('  speed=%-12s' % sl['speed']) if sl['speed'] else ''
                lf_s    = '' if sl['link_fail'] == 0 else '  [link_failure_count=%d]' % sl['link_fail']
                lines.append('  Slave %-14s  MII=%-7s%s%s'
                             % (sl['name'], mii_s, spd, lf_s))
        return '\n'.join(lines)
 
    def _bond_health_status(info):
        """Return OK / WARN / CRIT / INFO from parsed bond info dict."""
        if not info['slaves']:
            return 'INFO'
        if any(sl['mii'] == 'down' for sl in info['slaves']):
            return 'CRIT'
        is_ab = 'active-backup' in info['mode'].lower()
        if is_ab and info['active_slave'] not in ('N/A', '') and not info['active_slave']:
            return 'WARN'
        if any(sl['link_fail'] > 0 for sl in info['slaves']):
            return 'WARN'
        return 'OK'
 
    if os.path.isdir('/proc/net/bonding'):
        bond_files = sorted(glob.glob('/proc/net/bonding/*'))
        if not bond_files:
            rec.record_na('NETWORKING', 'Bond health', 'no bonding detected')
        else:
            all_lines = []; worst = 'OK'; score = {'OK': 0, 'INFO': 0, 'WARN': 1, 'CRIT': 2}
            cmd_str = 'sysfs /proc/net/bonding/<bond>'
            for bpath in bond_files:
                bname = os.path.basename(bpath)
                binfo = _parse_bond_file(bname, bpath)
                if binfo is None:
                    all_lines.append('Bond interface : %s  [ERROR - could not read %s]' % (bname, bpath))
                    if score.get(worst, 0) < score['WARN']: worst = 'WARN'
                    continue
                st = _bond_health_status(binfo)
                all_lines.append(_format_bond_output(bname, binfo))
                if score.get(st, 0) > score.get(worst, 0): worst = st
            rec.record_eval('NETWORKING', 'Bond health', worst,
                            cmd_str, '\n'.join(all_lines))
    else:
        rec.record_na('NETWORKING', 'Bond health', 'no bonding detected')
 
    # ── Team health ────────────────────────────────────────────
    # Discovers all team interfaces, parses teamdctl state per device, and
    # assigns OK / WARN / CRIT based on real health signals:
    #   OK   - all ports UP, active port present, no down-counts
    #   WARN - any port has a non-zero down-count (recovered but was flapping),
    #          or team has no ports configured
    #   CRIT - any port link DOWN right now, or activebackup has no active port
    # Works on RHEL 6, 7, and 8.
    # Sysfs is the primary source for ports, runner, and link state
    # (matches exactly what the reference shell and Python scripts produce).
    # teamdctl fills gaps sysfs cannot cover: active-port, down-count, role.
    #
    # Root-cause of previous 'no ports found' bug:
    #   (a) Old parser looked for 'up: true/false' which only appears in
    #       activebackup output — NOT in LACP. LACP uses 'link summary: up/down'
    #       under the 'link watches:' sub-block.
    #   (b) Some teamdctl versions emit port names WITHOUT a trailing colon
    #       ('en5' not 'en5:') so the old 's.endswith(":")' guard missed them.
    #   Both issues are bypassed by reading sysfs carrier directly.
 
    SYS_NET = '/sys/class/net'
 
    def _sysfs_read(path):
        """Read a sysfs text file; return stripped string or '' on any error."""
        try:
            fh = open(path, 'r')
            val = fh.read()
            fh.close()
            return val.strip()
        except Exception:
            return ''
 
    def _get_team_ifaces():
        """Return sorted list of team master interfaces on this host."""
        found = set()
        # Primary: /sys/class/net/<iface>/team/ directory exists for team masters
        if os.path.isdir(SYS_NET):
            for iface in os.listdir(SYS_NET):
                if os.path.isdir(os.path.join(SYS_NET, iface, 'team')):
                    found.add(iface)
        if found:
            return sorted(found)
        # Fallback: ip -o link show type team
        out, rc = run_cmd('ip -o link show type team 2>/dev/null')
        if rc == 0:
            for line in out.splitlines():
                parts = line.split(':', 2)
                if len(parts) >= 2:
                    name = parts[1].strip()
                    if name:
                        found.add(name)
        return sorted(found)
 
    def _get_runner(team):
        """Runner mode: sysfs first, teamdctl setup block as fallback."""
        for fname in ('runner', 'runner_name'):
            val = _sysfs_read(os.path.join(SYS_NET, team, 'team', fname))
            if val:
                return val
        raw, rc = run_cmd('teamdctl %s state 2>/dev/null' % team)
        if rc == 0:
            in_setup = False
            for line in raw.splitlines():
                s = line.strip()
                if s == 'setup:':
                    in_setup = True
                    continue
                if in_setup:
                    if not line.startswith(' '):
                        break
                    if s.startswith('runner:'):
                        val = s.split(':', 1)[1].strip()
                        if val:
                            return val
        return 'unknown'
 
    def _get_ports(team):
        """Sorted list of port names enslaved to team: sysfs then ip fallback."""
        ports_dir = os.path.join(SYS_NET, team, 'team', 'ports')
        if os.path.isdir(ports_dir):
            try:
                names = sorted(os.listdir(ports_dir))
                if names:
                    return names
            except Exception:
                pass
        out, rc = run_cmd('ip -o link show master %s 2>/dev/null' % team)
        if rc == 0:
            ports = []
            for line in out.splitlines():
                parts = line.split(':', 2)
                if len(parts) >= 2:
                    name = parts[1].strip()
                    if name:
                        ports.append(name)
            if ports:
                return sorted(set(ports))
        return []
 
    def _get_link_state(port):
        """'up' or 'down' for a port, using sysfs carrier then operstate."""
        carrier = _sysfs_read(os.path.join(SYS_NET, port, 'carrier'))
        if carrier == '1':
            return 'up'
        if carrier == '0':
            return 'down'
        oper = _sysfs_read(os.path.join(SYS_NET, port, 'operstate'))
        if oper:
            return 'up' if oper == 'up' else 'down'
        return 'unknown'
 
    def _parse_teamdctl_extras(team):
        """
        Parse teamdctl state for data sysfs cannot provide:
          active_port  (top-level runner: -> active port:)
          per-port link_summary  (link watches: -> link summary: up/down)
          per-port down_count    (instance[...] -> down count: N)
          per-port role          (per-port runner: -> active: true/false)
 
        Port headers accepted both WITH and WITHOUT trailing colon at indent==2
        to handle both observed teamdctl output variants.
        """
        raw, rc = run_cmd('teamdctl %s state 2>/dev/null' % team)
        extras = {'active_port': '', 'ports': {}}
        if rc != 0 or not raw.strip():
            return extras
 
        in_ports       = False
        in_runner_top  = False
        in_lw          = False   # inside link watches sub-block for cur_port
        in_port_runner = False   # inside per-port runner: sub-block
        cur_port       = None
 
        for line in raw.splitlines():
            s   = line.strip()
            ind = len(line) - len(line.lstrip())
 
            # Top-level section boundaries (no leading whitespace)
            if not line.startswith(' ') and not line.startswith('\t'):
                in_ports       = (s == 'ports:')
                in_runner_top  = (s == 'runner:')
                in_lw          = False
                in_port_runner = False
                cur_port       = None
                continue
 
            if in_runner_top:
                if s.startswith('active port:'):
                    extras['active_port'] = s.split(':', 1)[1].strip()
                continue
 
            if not in_ports:
                continue
 
            if ind == 2:
                # Port header: name with OR without trailing colon
                candidate = s.rstrip(':')
                if (candidate
                        and ' ' not in candidate
                        and candidate not in ('link', 'runner', 'setup',
                                              'ports', 'link watches')):
                    cur_port       = candidate
                    in_lw          = False
                    in_port_runner = False
                    if cur_port not in extras['ports']:
                        extras['ports'][cur_port] = {
                            'link_summary': '', 'down_count': 0, 'role': 'unknown'
                        }
                continue
 
            if cur_port is None:
                continue
 
            if ind == 4:
                in_lw          = (s == 'link watches:')
                in_port_runner = (s == 'runner:')
                continue
 
            if in_lw:
                if s.startswith('link summary:'):
                    val = s.split(':', 1)[1].strip().lower()
                    if val in ('up', 'down'):
                        extras['ports'][cur_port]['link_summary'] = val
                elif s.startswith('down count:'):
                    try:
                        extras['ports'][cur_port]['down_count'] = int(
                            s.split(':', 1)[1].strip())
                    except ValueError:
                        pass
                continue
 
            if in_port_runner:
                if s.startswith('active:'):
                    val = s.split(':', 1)[1].strip().lower()
                    extras['ports'][cur_port]['role'] = (
                        'active' if val == 'true' else 'standby')
                continue
 
        return extras
 
    def _build_team_info(team):
        """
        Assemble complete health info dict for one team interface:
          { runner, active_port, ports: {name: {up, down_count, role}} }
 
        For LACP runner:
          - active_port is set to 'N/A' (all ports active simultaneously)
          - port role is set to 'member' (LACP term for an active bond member)
        For activebackup runner:
          - active_port and role=active/standby are meaningful
        """
        runner  = _get_runner(team)
        ports   = _get_ports(team)
        extras  = _parse_teamdctl_extras(team)
 
        # For LACP, 'active port' concept does not apply — all ports are
        # simultaneously active members of the aggregation group.
        is_lacp = runner.lower() in ('lacp', 'loadbalance', 'roundrobin', 'broadcast')
        active_port = 'N/A' if is_lacp else extras['active_port']
 
        info = {'runner': runner, 'active_port': active_port, 'ports': {}}
 
        for pname in ports:
            ls = _get_link_state(pname)
            if ls == 'up':
                up = True
            elif ls == 'down':
                up = False
            else:
                # sysfs unavailable - fall back to teamdctl link summary
                td_ls = extras['ports'].get(pname, {}).get('link_summary', '')
                up = (True  if td_ls == 'up'   else
                      False if td_ls == 'down'  else None)
            pex = extras['ports'].get(pname, {})
            # For LACP: role='member' (all ports are active LACP members).
            # For activebackup: role is 'active' or 'standby' from teamdctl.
            role = 'member' if is_lacp else pex.get('role', 'unknown')
            info['ports'][pname] = {
                'up':         up,
                'down_count': pex.get('down_count', 0),
                'role':       role,
            }
 
        # If sysfs found no ports but teamdctl did, use teamdctl as fallback
        if not info['ports'] and extras['ports']:
            for pname, pex in extras['ports'].items():
                td_ls = pex.get('link_summary', '')
                up = (True  if td_ls == 'up'   else
                      False if td_ls == 'down'  else None)
                role = 'member' if is_lacp else pex.get('role', 'unknown')
                info['ports'][pname] = {
                    'up':         up,
                    'down_count': pex.get('down_count', 0),
                    'role':       role,
                }
 
        return info
 
    def _team_health_status(info):
        """Return OK / WARN / CRIT from assembled team info dict."""
        if not info['ports']:
            return 'WARN'
        # activebackup with no active port = failover failure (CRIT).
        # LACP/loadbalance: active_port is 'N/A' (expected) — not a failure.
        if (info['runner'] == 'activebackup'
                and info['active_port'] not in ('N/A',)
                and not info['active_port']):
            return 'CRIT'
        if any(pd['up'] is False for pd in info['ports'].values()):
            return 'CRIT'
        if any(pd['down_count'] > 0 for pd in info['ports'].values()):
            return 'WARN'
        return 'OK'
 
    def _format_team_output(team_name, info):
        """Produce structured human-readable output for one team interface."""
        # Active port label differs by runner type:
        # - activebackup: show which port is currently forwarding
        # - LACP/loadbalance/roundrobin: all ports active, N/A is expected and correct
        is_lacp = info['runner'].lower() in ('lacp', 'loadbalance', 'roundrobin', 'broadcast')
        if is_lacp:
            ap_line = 'Active port    : N/A (all ports active, %s)' % info['runner'].upper()
        else:
            ap_line = 'Active port    : %s' % (info['active_port'] or 'none')
        lines = [
            'Team interface : %s' % team_name,
            'Runner mode    : %s' % info['runner'],
            ap_line,
        ]
        if not info['ports']:
            lines.append('Ports          : no ports found')
        else:
            lines.append('Ports          : %d configured' % len(info['ports']))
            for pname in sorted(info['ports']):
                pd   = info['ports'][pname]
                up_s = ('UP'   if pd['up'] is True  else
                        'DOWN' if pd['up'] is False else 'UNKNOWN')
                dc   = pd['down_count']
                dcs  = '' if dc == 0 else '  [down count: %d]' % dc
                lines.append('  Port %-14s  link=%-7s  role=%-8s%s'
                             % (pname, up_s, pd['role'], dcs))
        return '\n'.join(lines)
 
    if have_bin('teamdctl'):
        team_ifaces = _get_team_ifaces()
        if not team_ifaces:
            rec.record_na('NETWORKING', 'Team health',
                          'teamdctl present but no team interfaces found')
        else:
            all_lines = []; worst = 'OK'; score = {'OK': 0, 'WARN': 1, 'CRIT': 2}
            cmd_str = 'teamdctl <team> state  +  /sys/class/net/<port>/carrier'
            for t in team_ifaces:
                info = _build_team_info(t)
                st   = _team_health_status(info)
                all_lines.append(_format_team_output(t, info))
                all_lines.append('')
                if score.get(st, 0) > score.get(worst, 0):
                    worst = st
            while all_lines and all_lines[-1] == '':
                all_lines.pop()
            rec.record_eval('NETWORKING', 'Team health', worst,
                            cmd_str, '\n'.join(all_lines))
    else:
        rec.record_na('NETWORKING', 'Team health',
                      "'teamdctl' not installed / not in PATH")
 
    if have_bin('ip'):
        rec.record_cmd('NETWORKING', 'NIC state DOWN',
                       "ip link show | grep -i 'state DOWN' || true")
        # Only capture MTU and link state for non-loopback interfaces; skip RX/TX counters
        rec.record_cmd('NETWORKING', 'NIC counters',
                       "ip link show | grep -v '^[[:space:]]' | grep -v '^1:' || true")
    else:
        rec.record_na('NETWORKING', 'NIC state DOWN', 'ip not installed')
        rec.record_na('NETWORKING', 'NIC counters',   'ip not installed')
 
    rec.record_if_have('NETWORKING', 'CRC Errors on interfaces', 'ethtool',
                       r"for i in $(ls /sys/class/net | grep -v '^lo$'); do"
                       r" echo '====' $i;"
                       r" ethtool -S $i 2>/dev/null | grep -Ei 'crc|fcs|align|jabber|symbol|rx_errors|tx_errors|drop|miss'"
                       r" || echo 'No counters/unsupported'; done")
 
    # ── NTP ──────────────────────────────────────────────────────────────────
    log_info('NTP')
    rec.record_cmd('NTP', 'Current time', 'date')
    if have_bin('chronyc'):
        trk_out, _ = run_cmd('chronyc tracking 2>/dev/null')
        if re.search(r'Leap status.*Normal', trk_out, re.IGNORECASE):
            rec.record_eval('NTP', 'NTP/Chrony sync status', 'OK',   'chronyc tracking', trk_out)
        else:
            rec.record_eval('NTP', 'NTP/Chrony sync status', 'WARN', 'chronyc tracking', trk_out)
        rec.record_cmd('NTP', 'Chrony sources', 'chronyc sources 2>/dev/null || true')
    elif have_bin('ntpq'):
        peers_out, _ = run_cmd('ntpq -pn 2>/dev/null')
        # synced if any line starts with *
        synced = any(l.startswith('*') for l in peers_out.splitlines())
        status = 'OK' if synced else 'WARN'
        rec.record_eval('NTP', 'NTP sync status', status, 'ntpq -pn', peers_out)
    else:
        rec.record_na('NTP', 'NTP/Chrony sync status',
                      'neither chronyc nor ntpq installed')
 
    # ── HARDWARE ERRORS ───────────────────────────────────────────────────────
    log_info('HARDWARE')
    if have_bin('journalctl'):
        hw_out, _ = run_cmd(
            "journalctl -k --since today 2>/dev/null"
            " | grep -Ei 'mce|hardware error|edac|I/O error|critical|fatal|crc'"
            " | tail -200"
        )
        if hw_out.strip():
            rec.record_eval('HARDWARE', 'Kernel/hardware errors today', 'WARN',
                            'journalctl -k --since today|grep...', hw_out)
        else:
            rec.record_eval('HARDWARE', 'Kernel/hardware errors today', 'OK',
                            'journalctl -k --since today|grep...', 'No kernel/hardware errors found today')
    elif os.path.isfile('/var/log/messages'):
        hw_out, _ = run_cmd(
            "grep -Ei 'mce|hardware error|edac|I/O error|CRITICAL|WARNING|fatal|crc'"
            " /var/log/messages 2>/dev/null | tail -200"
        )
        if hw_out.strip():
            rec.record_eval('HARDWARE', 'Syslog hardware errors', 'WARN',
                            'grep.../var/log/messages', hw_out)
        else:
            rec.record_eval('HARDWARE', 'Syslog hardware errors', 'OK',
                            'grep.../var/log/messages', 'No hardware errors found')
    else:
        rec.record_na('HARDWARE', 'Hardware errors',
                      'no journalctl and /var/log/messages not present')
 
    # ── iSCSI ────────────────────────────────────────────────────────────────
    log_info('ISCSI')
    rec.record_cmd('ISCSI', 'iscsid service status',
                   'service iscsid status 2>/dev/null || true')
    rec.record_if_have('ISCSI', 'iSCSI sessions', 'iscsiadm',
                       'iscsiadm -m session 2>/dev/null || true')
 
    # ── BACKUP ───────────────────────────────────────────────────────────────
    log_info('BACKUP')
    backup_dir = '/backup'
    if not os.path.isdir(backup_dir):
        rec.record_na('BACKUP', 'System Backup Status', '/backup directory not present')
    else:
        # check if already mounted
        mnt_out, _ = run_cmd('mountpoint -q %s 2>/dev/null && echo MOUNTED || echo NOT_MOUNTED' % backup_dir)
        if 'MOUNTED' in mnt_out:
            rec.record_cmd('BACKUP', 'System Backup Status', 'ls -ltr /backup | tail -20')
        else:
            # check fstab
            fstab_out, _ = run_cmd(
                "grep -E '^[^#].*[[:space:]]%s[[:space:]]' /etc/fstab 2>/dev/null" % backup_dir
            )
            if fstab_out.strip():
                mt_rc = os.system('mount %s >/dev/null 2>&1' % backup_dir)
                if mt_rc == 0:
                    bk_out, _ = run_cmd('ls -ltr %s 2>/dev/null | tail -20' % backup_dir)
                    os.system('umount %s >/dev/null 2>&1' % backup_dir)
                    rec.record_eval('BACKUP', 'System Backup Status', 'INFO',
                                    'mount/ls/umount /backup', bk_out)
                else:
                    rec.record_eval('BACKUP', 'System Backup Status', 'WARN',
                                    'mount /backup', 'Unable to mount /backup to verify backups')
            else:
                rec.record_na('BACKUP', 'System Backup Status',
                              '/backup not mounted and no fstab entry found')
 
    # ── SECURITY ─────────────────────────────────────────────────────────────
    log_info('SECURITY')
    rec.record_cmd('SECURITY', 'Auditd state',
                   'service auditd status 2>/dev/null || true')
    rec.record_cmd('SECURITY', 'Audit filesystem headroom',
                   "df -h /var/log/audit 2>/dev/null || echo 'N/A - /var/log/audit not present'")
    rec.record_cmd('SECURITY', 'PATH writable dirs',
                   'for d in $(echo $PATH | tr \':\' \' \'); do test -w "$d" && ls -ld "$d"; done || true')
    rec.record_if_have('SECURITY', 'SELinux mode',         'getenforce',
                       'getenforce 2>/dev/null || true')
    rec.record_if_have('SECURITY', 'SELinux AVCs (today)', 'ausearch',
                       'ausearch -m avc -ts today 2>/dev/null | tail -50 || true')
    rec.record_if_have('SECURITY', 'SSHD effective crypto', 'sshd',
                       "sshd -T 2>/dev/null | grep -Ei"
                       " 'ciphers|macs|kexalgorithms|permitrootlogin|passwordauthentication'"
                       " || true")
    rec.record_cmd('SECURITY', 'SSHD config crypto lines',
                   "grep -iE '^(Ciphers|MACs|KexAlgorithms)' /etc/ssh/sshd_config 2>/dev/null || true")
 
    # ── PROCESSES ────────────────────────────────────────────────────────────
    log_info('PROCESSES')
    rec.record_cmd('PROCESSES', 'Zombie processes',
                   r"ps -eo pid,ppid,stat,cmd 2>/dev/null | awk '$3 ~ /Z/ {print}' || true")
 
    # ── SERVICES ─────────────────────────────────────────────────────────────
    log_info('SERVICES')
    rec.record_cmd('SERVICES', 'Service status (SysV)',
                   'service --status-all 2>/dev/null || true')
    rec.record_cmd('SERVICES', 'Chkconfig list (head)',
                   'chkconfig --list 2>/dev/null | head -200 || true')
 
    # ── PATCHING ─────────────────────────────────────────────────────────────
    log_info('PATCHING')
    if have_bin('yum'):
        rec.record_cmd('PATCHING', 'Available patches (count)',
                       "yum -q check-update 2>/dev/null"
                       " | grep -Ev 'Loaded plugins|Obsoleting Packages' | wc -l")
        rec.record_cmd('PATCHING', 'Security patches (count)',
                       "yum -q updateinfo list security 2>/dev/null | wc -l"
                       " || echo 'N/A - yum updateinfo not available'")
    else:
        rec.record_na('PATCHING', 'Available patches (count)', 'yum not installed')
        rec.record_na('PATCHING', 'Security patches (count)',  'yum not installed')
 
    rec.record_cmd('PATCHING', 'Last 20 installed packages',
                   'rpm -qa --last 2>/dev/null | head -20 || true')
 
    if have_bin('needs-restarting'):
        nr_out, nr_rc = run_cmd('needs-restarting -r 2>/dev/null')
        if nr_rc == 0:
            rec.record_eval('PATCHING', 'Reboot required', 'OK',
                            'needs-restarting -r', 'Reboot NOT required')
        else:
            rec.record_eval('PATCHING', 'Reboot required', 'WARN',
                            'needs-restarting -r', 'Reboot MAY be required after updates')
    else:
        rec.record_na('PATCHING', 'Reboot required',
                      'needs-restarting not found (install yum-utils)')
 
    rec.record_cmd('PATCHING', 'RPM verification',
                   'rpm -Va --nofiles --nodigest --nosignature 2>/dev/null | head -200 || true')
 
    # ── ENTERPRISE AGENTS ────────────────────────────────────────────────────
    # Use systemctl is-active / service status to get a clean state word only.
    # Avoid ps -ef which leaks ever-changing TIME/STIME columns into the output.
    log_info('AGENTS')
    rec.record_cmd('AGENTS', 'SentinelOne',
                   "{ systemctl is-active sentinelone 2>/dev/null"
                   " || service sentinelone status 2>/dev/null"
                   " | grep -Eo '(running|stopped|inactive|failed|active)' | head -1; } || echo 'not-found'")
    rec.record_cmd('AGENTS', 'Splunk / SplunkForwarder',
                   "{ systemctl is-active SplunkForwarder splunkforwarder splunk 2>/dev/null | head -1"
                   " || service splunkforwarder status 2>/dev/null"
                   " | grep -Eo '(running|stopped|inactive|failed|active)' | head -1"
                   " || /opt/splunkforwarder/bin/splunk status 2>/dev/null"
                   " | grep -Eo '(running|stopped|not running)' | head -1; } || echo 'not-found'")
    rec.record_cmd('AGENTS', 'Dynatrace OneAgent',
                   "{ systemctl is-active oneagent 2>/dev/null"
                   " || service oneagent status 2>/dev/null"
                   " | grep -Eo '(running|stopped|inactive|failed|active)' | head -1"
                   " || { pgrep -x 'oneagentd' >/dev/null 2>&1 && echo 'running' || echo 'stopped'; }; } || echo 'not-found'")
    rec.record_cmd('AGENTS', 'IBM UCD Agent',
                   "{ pgrep -f 'urban|ucd|deploy.agent' >/dev/null 2>&1"
                   " && echo 'running' || echo 'stopped'; } 2>/dev/null || echo 'not-found'")
 
    # Flush CSV to disk
    csv_rep.flush()
 
    print()
    print('%s%s[OK] %s checks complete%s' % (GRN, BOLD, mode.upper(), RST))
    print('  %sCSV:%s %s' % (BOLD, RST, outfile))
 
    # Generate HTML report
    html_path = outfile[:-4] + '_report.html'
    build_prepost_html(csv_rep.rows, mode, outfile, html_path)
    print('  %sHTML:%s %s' % (BOLD, RST, html_path))
    print()
 
    return csv_rep.rows, outfile
 
 
# ---------------------------------------------------------------------------
# COMPARE MODE  (mirrors do_compare() in the shell script)
# ---------------------------------------------------------------------------
 
def load_csv_for_compare(path):
    """Load a pre/post CSV into a dict keyed by (section, parameter)."""
    result = {}
    try:
        if PY2:
            # Python 2: csv works with bytes
            with open(path, 'rb') as fh:
                reader = csv.DictReader(
                    fh,
                    delimiter=b'|',
                    quotechar=b'"'
                )
                for row in reader:
                    clean = {}
                    for k, v in row.items():
                        k_str = k.decode('utf-8', 'replace').strip() if isinstance(k, bytes) else k.strip()
                        v_str = v.decode('utf-8', 'replace') if isinstance(v, bytes) else v
                        clean[k_str] = v_str
                    key = (clean.get('section', ''), clean.get('parameter', ''))
                    result[key] = clean
        else:
            # Python 3: csv works with str
            with csv_open_read(path) as fh:
                reader = csv.DictReader(fh, delimiter='|', quotechar='"')
                for row in reader:
                    clean = {}
                    for k, v in row.items():
                        clean[to_str(k).strip()] = to_str(v)
                    key = (clean.get('section', ''), clean.get('parameter', ''))
                    result[key] = clean
    except Exception as exc:
        log_error('Failed to load %s: %s' % (path, exc))
        sys.exit(1)
    return result
 
 
def normalize_output(output, section, parameter):
    """Normalize output by removing time-dependent values that are expected to change.
    This allows intelligent comparison focusing on functional changes only.
    
    CONFIGURATION: Customize which parameters are ignored during comparison
    ========================================================================
    Add parameters below that should be considered "expected to change" and thus
    not flagged in comparison reports. This is useful for time-dependent values,
    PIDs, timestamps, etc. that naturally change between pre and post checks.
    """
    
    if not output:
        return output
    
    # ========================================================================
    # COMPARISON IGNORE RULES - CUSTOMIZE HERE
    # ========================================================================
    # Define patterns of expected changes that should be ignored in comparisons.
    # - Use r'.*' to completely ignore a parameter (treats any change as NOCHANGE)
    # - Use None to keep the parameter (changes will be flagged normally)
    # ========================================================================
    
    ignore_patterns = {
        # ── SYSTEM ────────────────────────────────────────────────────────────
        'SYSTEM': {
            'Uptime':        r'.*',   # Always changes — IGNORE completely
            'Current time':  r'.*',   # Always changes — IGNORE completely
            # All others compared normally (global timestamp/PID strip applied)
        },
 
        # ── NTP ───────────────────────────────────────────────────────────────
        # NTP normalizer further filters these to 3 key fields only
        'NTP': {
            'Current time': r'.*',    # Always changes — IGNORE completely
            # All NTP sync/source params compared via NTP normalizer
        },
 
        # ── NETWORKING ────────────────────────────────────────────────────────
        # Parameter names must exactly match what record_cmd uses
        'NETWORKING': {
            # No params completely ignored — all are compared.
            # NIC counters normalizer strips RX/TX bytes (only MTU/state kept).
        },
 
        # ── FILESYSTEMS ───────────────────────────────────────────────────────
        # Filesystem normalizer strips tmpfs; inode normalizer buckets counts.
        # All params compared — none ignored completely.
        'FILESYSTEMS': {},
 
        # ── SERVICES ──────────────────────────────────────────────────────────
        # SysV normalizer reduces service --status-all to per-service state map.
        # chkconfig --list is compared as plain text (not treated as SysV table).
        'SERVICES': {
            'Chkconfig list (head)': None,   # compared as-is after global strip
        },
 
        # ── STORAGE ───────────────────────────────────────────────────────────
        # All storage params compared — multipath normalizer strips timestamps.
        'STORAGE': {},
 
        # ── PATCHING ──────────────────────────────────────────────────────────
        'PATCHING': {},   # All params compared normally
 
        # ── AGENTS ────────────────────────────────────────────────────────────
        # Agent normalizer reduces output to single state word: running/stopped
        'AGENTS': {},     # All params compared via agent normalizer
 
        # ── REMAINING SECTIONS ────────────────────────────────────────────────
        # HARDWARE, ISCSI, BACKUP, SECURITY, PROCESSES, CLUSTERING:
        # All params compared with global timestamp/PID normalization only.
    }
    
    # ========================================================================
    # END CONFIGURATION
    # ========================================================================
    
    # Check if this parameter should be ignored completely
    if section in ignore_patterns:
        if parameter in ignore_patterns[section]:
            pattern = ignore_patterns[section][parameter]
            if pattern == r'.*':
                # Return a normalized constant to indicate "expected to change"
                return '[TIME_DEPENDENT_VALUE]'
    
    # === GLOBAL PRE-NORMALIZATION: strip time/PID patterns from ALL sections ===
    # This runs unconditionally so no section can leak timestamps or PIDs into diffs.
    normalized = output
 
    # ISO datetime: 2026-02-18 10:04:05
    normalized = re.sub(r'\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}', '[TIMESTAMP]', normalized)
    # Compact datetime: 20260218_100405
    normalized = re.sub(r'\d{8}_\d{6}', '[TIMESTAMP]', normalized)
    # Month-day-time: Feb 18 10:04 or Feb 18 10:04:05 (also handles "Feb  3 22:14")
    normalized = re.sub(r'[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}(:\d{2})?', '[TIMESTAMP]', normalized)
    # Weekday + month-day-year: "Thu Feb 19 2026" or "Thu Feb 19 2026 10:30:45" (rpm --last)
    normalized = re.sub(r'[A-Z][a-z]{2}\s+[A-Z][a-z]{2}\s+\d{1,2}\s+\d{4}(\s+\d{2}:\d{2}:\d{2})?', '[TIMESTAMP]', normalized)
    # Day-month-year: "19 Feb 2026" or "19 Feb 2026 10:30:45" (rpm/yum log format)
    normalized = re.sub(r'\b\d{1,2}\s+[A-Z][a-z]{2}\s+\d{4}(\s+\d{2}:\d{2}:\d{2})?\b', '[TIMESTAMP]', normalized)
    # Weekday + HH:MM: "Mon 14:22", "Tue 09:00" (journal/log format)
    normalized = re.sub(r'\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+\d{1,2}:\d{2}\b', '[TIMESTAMP]', normalized)
    # HH:MM:SS standalone — SAFE version: only match when NOT part of a longer
    # colon-chain like WWPN (20:00:00:90:fa), PCI addr (0000:04:00.0), or SCSI (8:16)
    # Negative lookahead (?!:[0-9a-fA-F0-9]) prevents matching when more colon-parts follow
    normalized = re.sub(r'\b(\d{1,2}:\d{2}:\d{2})\b(?!:[0-9a-fA-F0-9])', '[TIME]', normalized)
    # NOTE: Do NOT strip standalone HH:MM — it matches device major:minor (8:16),
    # SCSI addresses (1:0:0:0), PCI subaddresses.  The Month-day and weekday
    # patterns above already catch real 2-part timestamps in context.
    # Audit epoch timestamps: msg=audit(1771515116.119:98048)  — epoch:serial
    normalized = re.sub(r'msg=audit\(\d+\.\d+:\d+\)', 'msg=audit([TS])', normalized)
    # Volatile systemctl unit metrics — change every run, never meaningful
    normalized = re.sub(r'(?m)^\s*(Memory|CPU|Tasks|CGroup|Drop-In|Loaded|Active|Docs|Process|Main PID|Control):.*$', '', normalized)
    # Hex memory addresses (syscall args a0=7fadb71..., pointer values)
    normalized = re.sub(r'\b(a[0-9]|ppid|pid|ses)=(?:0x)?[0-9a-f]{5,}\b', r'\1=[ADDR]', normalized)
    # PIDs in key=value form (decimal): pid=1234, ino=98765 (audit AVC records)
    # Note: AVC uses "ino=" not "inode=" for inode numbers
    normalized = re.sub(r'\bpid=\d+\b', 'pid=[PID]', normalized)
    normalized = re.sub(r'\bino=\d+\b', 'ino=[INO]', normalized)
    # Inode numbers from audit PATH records: inode=6065702
    normalized = re.sub(r'\binode=\d+\b', 'inode=[INO]', normalized)
    # Socket/temp file paths with PIDs: chronyc.435150.sock
    normalized = re.sub(r'(?<=[./])\d{4,7}(?=[./])', '[PID]', normalized)
    # PIDs from ps output — strip leading columns: PID PPID STAT CMD
    # Handles both: "435284 435282 Zs [sh]" and "  1234  1000 Ss /sbin/init"
    normalized = re.sub(r'(?m)^\s*\d+\s+\d+\s+\d+\s+\d+\s+', '', normalized)
    # Also strip 2-col PID PPID prefix from ps -eo pid,ppid,stat,cmd format
    normalized = re.sub(r'(?m)^\s{0,6}\d{1,7}\s{1,7}\d{1,7}\s+(\S)', r'\1', normalized)
    # VCS/cluster uptime values inside parentheses: "(uptime: 5 days, 3:24)"
    normalized = re.sub(r'(?i)\(uptime:[^)]*\)', '(uptime:[DURATION])', normalized)
    # Chrony/NTP "last check" counter in various formats: "last check: 3s ago"
    normalized = re.sub(r'(?i)last\s+check\s*:\s*\d+\w*', 'last check: [TIME]', normalized)
 
    # === NTP / CHRONY NORMALIZATION ===
    # Only 3 fields matter when comparing NTP state:
    #   A. remote + marker (* + - x blank) — which server is selected
    #   B. reach (377 = healthy, <377 = degrading, 0 = unreachable)
    #   C. offset (ms) — bucketed by severity threshold
    #
    # ntpq -pn output columns (space-separated):
    #   remote  refid  st  t  when  poll  reach  delay  offset  jitter
    # chronyc tracking output is key:value lines.
    if 'NTP' in section.upper() or 'ntp' in parameter.lower() or 'chrony' in parameter.lower():
        lines = normalized.split('\n')
 
        # ── ntpq -pn table format ──────────────────────────────────────────
        # Detect by presence of a header line with "remote" and "refid"
        is_ntpq = any('remote' in l.lower() and 'refid' in l.lower() for l in lines)
        if is_ntpq:
            peer_summaries = []
            for line in lines:
                line_s = line.strip()
                # Skip blank, header (starts with ' ' or 'remote'), and separator lines
                if not line_s or line_s.startswith('remote') or line_s.startswith('='):
                    continue
                # First char is the marker: * + - x (space = ignored)
                marker = line_s[0] if line_s[0] in ('*', '+', '-', 'x') else ' '
                # Rest of line: split fields
                parts = line_s[1:].split() if line_s[0] in ('*', '+', '-', 'x') else line_s.split()
                if len(parts) < 9:
                    continue
                remote = parts[0]   # IP/hostname of peer
                # reach is col index 6 (0-based after remote)
                # delay=7, offset=8, jitter=9
                try:
                    reach_val = int(parts[6], 8)   # octal → decimal
                except ValueError:
                    reach_val = -1
                try:
                    offset_ms = float(parts[7])    # offset in ms (ntpq col 8 = offset)
                except (ValueError, IndexError):
                    offset_ms = 0.0
 
                # Reach status bucket
                if reach_val == 255:   # 377 octal = 255 decimal = fully reachable
                    reach_label = 'OK(377)'
                elif reach_val == 0:
                    reach_label = 'UNREACHABLE(0)'
                elif reach_val > 0:
                    reach_label = 'DEGRADED(%s)' % parts[6]
                else:
                    reach_label = 'UNKNOWN'
 
                # Offset severity bucket (in ms)
                abs_off = abs(offset_ms)
                if abs_off <= 50.0:
                    off_label = 'OK(<=50ms)'
                elif abs_off <= 100.0:
                    off_label = 'WARN(<=100ms)'
                elif abs_off < 500.0:
                    off_label = 'WARN(<500ms)'
                else:
                    off_label = 'CRIT(>=500ms)'
 
                peer_summaries.append(
                    'peer=%s marker=%s reach=%s offset=%s' % (
                        remote, marker, reach_label, off_label)
                )
            # Strip 'when' column (seconds since last poll, always changes)
            cleaned = []
            for s in peer_summaries:
                # Remove the 'when' value (4th numeric field after remote)
                s = re.sub(r'(\S+\s+\d+\s+\d+\s+\d+\s+)\d+(\s+)', r'\1[WHEN]\2', s)
                cleaned.append(s)
            normalized = '\n'.join(sorted(cleaned)) if cleaned else normalized
 
        # ── chronyc sources format (separate from tracking) ──────────────
        # Strip poll-counter 'when' column — changes every run, not meaningful
        # Real chronyc sources format (2-char MS prefix):
        #   ^+ ns21.example.com   2  10   377   181    -26us[  -26us] +/- 7995us
        #   ^* ns32.example.com   2  10   377   394    -26us[  -26us] +/- 8316us
        # MS field is 2 chars: first=source_type (^=NTP, =PPS), second=selection (* + - ?)
        if 'source' in parameter.lower():
            src_lines = []
            for line in lines:
                ls = line.strip()
                # Skip blank, separator (===), and header (MS Name/IP...) lines
                if not ls or ls.startswith('=') or ls.startswith('MS') or ls.startswith('-'):
                    continue
                # Match: 2-char MS field, name, stratum, poll, reach, WHEN(LastRx), rest
                m2 = re.match(r'^(..)\s*(\S+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(.*)', ls)
                if m2:
                    ms_field, name2, strat2, poll2, reach2, _when, rest2 = m2.groups()
                    # ms_field: e.g. "^+" or "^*" or "^ " — keep it for selection change detection
                    sel_marker = ms_field.strip() or ' '
                    # Bucket reach: 377 = full = OK, 0 = unreachable, anything else = degraded
                    reach_ok2 = 'OK(377)' if reach2 == '377' else (
                        'UNREACHABLE(0)' if reach2 == '0' else 'DEGRADED(%s)' % reach2)
                    # Keep the offset/error values (rest2) — they matter for health comparison
                    src_lines.append('%s %s reach=%s %s' % (
                        sel_marker, name2, reach_ok2, rest2.strip()))
            if src_lines:
                normalized = '\n'.join(sorted(src_lines))
            return normalized
 
        # ── chronyc tracking format ────────────────────────────────────────
        else:
            kept = []
            for line in lines:
                line_low = line.lower()
                # Keep only: Reference ID, System time offset, Leap status
                if (re.search(r'reference\s+id', line_low) or
                        re.search(r'system\s+time', line_low) or
                        re.search(r'leap\s+status', line_low) or
                        re.search(r'sync\s+state', line_low) or
                        re.search(r'synchronized', line_low)):
                    if 'system time' in line_low:
                        # Bucket offset by severity
                        m = re.search(r'([+-]?\d+\.?\d*)\s*(seconds?|ms|us)', line, re.IGNORECASE)
                        if m:
                            try:
                                val = float(m.group(1))
                                unit = m.group(2).lower()
                                if 'ms' in unit:
                                    val /= 1000.0
                                elif 'us' in unit:
                                    val /= 1000000.0
                                abs_v = abs(val)
                                if abs_v <= 0.05:
                                    label = '[OFFSET_OK]'
                                elif abs_v <= 0.5:
                                    label = '[OFFSET_WARN]'
                                else:
                                    label = '[OFFSET_CRIT]'
                                kept.append(re.sub(
                                    r'(?i)[+-]?\d+\.?\d*\s*(seconds?|ms|us)', label, line))
                            except ValueError:
                                kept.append(line)
                        else:
                            kept.append(line)
                    else:
                        kept.append(line)
            normalized = '\n'.join(kept) if kept else normalized
    
    # === FILESYSTEM NORMALIZATION ===
    # Remove tmpfs lines completely from filesystem comparisons.
    # Also collapse internal whitespace — df pads columns based on the widest value
    # in each run, so identical data may look like:
    #   "524288     3   524285    1%"  vs  "524288      3   524285    1%"
    # Collapsing spaces to single space makes these compare equal (the real fix).
    if 'FILESYSTEM' in section.upper() or 'filesystem' in parameter.lower():
        lines = normalized.split('\n')
        filtered_lines = []
        for line in lines:
            ls = line.strip()
            if not ls:
                continue
            parts = ls.split()
            device = parts[0] if parts else ''
            # Only keep lines backed by a real storage device or NFS share.
            # This naturally excludes ALL volatile/pseudo/virtual fs types:
            #   tmpfs, devtmpfs, sysfs, proc, cgroup, cgroup2, overlay,
            #   gvfsd-fuse, fusectl, nsfs, hugetlbfs, mqueue, configfs,
            #   systemd-1, none, etc. — without needing an exhaustive keyword list.
            # Keep:
            #   /dev/sda1, /dev/mapper/*, /dev/loop* → device starts with '/'
            #   server:/export, server.fqdn:/path    → NFS "host:/path" pattern
            is_block = device.startswith('/')
            is_nfs   = (':/' in device) and (not device.startswith('/'))
            if not (is_block or is_nfs):
                continue
            # Collapse internal whitespace: df pads columns per-run, so
            # "488M  118M" and "488M   118M" compare equal after this.
            filtered_lines.append(re.sub(r'[ \t]+', ' ', ls))
        # === INODE UTILIZATION NORMALISATION (df -Pi) ===
        # Excel spec: detect EXHAUSTION risk, not track exact inode counts.
        # Exact inode counts (IUsed/IFree) fluctuate every run as files are
        # created/deleted. Only the IUse% BUCKET matters for comparison.
        # Buckets: OK (<80%) | WARN (80-89%) | CRIT (>=90%)
        # This prevents false-positive CHANGED_OUTPUT when only 1-2 inodes changed
        # but the usage percentage is still identical (e.g. 3→4 inodes, both = 1%).
        if 'inode' in parameter.lower() or 'df -pi' in parameter.lower():
            inode_lines = []
            for line in filtered_lines:
                ls = line.strip()
                if not ls:
                    continue
                # Skip header lines
                if ls.lower().startswith('filesystem') or 'inodes' in ls.lower():
                    inode_lines.append(ls)
                    continue
                parts = ls.split()
                # df -Pi format: device [inodes] [iused] [ifree] [iuse%] [mount]
                # After our whitespace collapse, at least 5 tokens expected
                if len(parts) >= 5:
                    device = parts[0]
                    # Find the IUse% token (ends with '%')
                    pct_str = None
                    mount = ''
                    for j, tok in enumerate(parts[1:], 1):
                        if tok.endswith('%'):
                            pct_str = tok.rstrip('%')
                            if j + 1 < len(parts):
                                mount = parts[j + 1]
                            break
                    if pct_str is not None:
                        try:
                            pct = int(pct_str)
                            bucket = 'OK' if pct < 80 else ('WARN' if pct < 90 else 'CRIT')
                            inode_lines.append('%s [INODE_COUNTS] %s%% [%s] %s' % (
                                device, pct_str, bucket, mount))
                        except ValueError:
                            inode_lines.append(ls)
                    else:
                        inode_lines.append(ls)
                else:
                    inode_lines.append(ls)
            filtered_lines = inode_lines
        
        normalized = '\n'.join(l for l in filtered_lines if l)  # drop blank lines too
 
    # === CIFS ACCESSIBILITY NORMALISATION ===
    # Output contains a volatile detail line per mount:
    #   ACCESSIBLE  |  14 items  |  newest: Feb 10 11:45  report.xlsx
    # Item count and newest-file timestamp change every run. For compare,
    # only the status word (ACCESSIBLE) and mountpoint matter.
    # CRIT/WARN detail lines (HUNG / ERROR) are preserved verbatim.
    if parameter == 'CIFS/SMB accessibility (ls -ltr)':
        normalized = re.sub(
            r'^(\s*ACCESSIBLE)\s*\|.*$', r'\1', normalized, flags=re.MULTILINE)
    
    # === PING RTT NORMALIZATION ===
    # Excel spec: Ping RTT values (latency fluctuates) — strip them always
    if 'NETWORK' in section.upper() and any(w in parameter.lower() for w in ('route', 'ping', 'dns', 'gateway')):
        normalized = re.sub(r'time=\d+\.?\d*\s*ms', 'time=[RTT]', normalized)
        normalized = re.sub(r'rtt\s+min/avg/max[^\n]*', 'rtt=[RTT]', normalized)
        normalized = re.sub(r'\d+\.\d+/\d+\.\d+/\d+\.\d+/\d+\.\d+\s*ms', '[RTT]', normalized)
 
    # === NETWORK STATISTICS NORMALIZATION ===
    # For NIC counters: skip loopback entirely, keep only link state and MTU fields
    if 'NIC' in parameter or ('NETWORK' in section.upper() and 'counter' in parameter.lower()):
        # Remove the loopback interface block (interface index 1: lo ...)
        # Split into per-interface blocks and drop loopback
        lines = normalized.split('\n')
        filtered_lines = []
        skip_iface = False
        for line in lines:
            # Interface header line: "2: eth0: <FLAGS> mtu 1500 ..."
            iface_match = re.match(r'^\d+:\s+(\S+):', line)
            if iface_match:
                iface_name = iface_match.group(1).rstrip(':')
                # Skip loopback (lo)
                if iface_name == 'lo':
                    skip_iface = True
                else:
                    skip_iface = False
                    # Retain only the interface header line (contains link state and MTU)
                    filtered_lines.append(line)
            elif not skip_iface and line.strip():
                # Skip RX/TX stats lines (lines inside an interface block that are not the header)
                # Keep nothing inside the block - we only need the header for MTU/state
                pass  # drop sub-lines; all relevant info (mtu, state) is on the header
        normalized = '\n'.join(filtered_lines)
    elif 'NETWORK' in section.upper() or 'network' in parameter.lower() or 'interface' in parameter.lower():
        # General network normalization: remove RX/TX counters
        normalized = re.sub(r'RX bytes:\d+', 'RX bytes:[BYTES]', normalized)
        normalized = re.sub(r'TX bytes:\d+', 'TX bytes:[BYTES]', normalized)
        normalized = re.sub(r'RX packets:\d+', 'RX packets:[PKTS]', normalized)
        normalized = re.sub(r'TX packets:\d+', 'TX packets:[PKTS]', normalized)
        normalized = re.sub(r'\d+\s+bytes\s+\d+\s+packets', '[BYTES] bytes [PKTS] packets', normalized)
        normalized = re.sub(r'RX:\s*\d+', 'RX: [BYTES]', normalized)
        normalized = re.sub(r'TX:\s*\d+', 'TX: [BYTES]', normalized)
        normalized = re.sub(r'errors:\s*0+\s', 'errors: [ZERO] ', normalized)
        normalized = re.sub(r'dropped:\s*0+\s', 'dropped: [ZERO] ', normalized)
 
    # === TEAM HEALTH NORMALISATION ===
    # Mask exact down-count integer so a port bouncing N vs M times does not
    # cause spurious CHANGED_OUTPUT. The token is preserved so compare still
    # detects a port that was stable in PRE but has any non-zero count in POST.
    if section == 'NETWORKING' and parameter == 'Team health':
        normalized = re.sub(
            r'\[down count:\s*\d+\]', '[down count: N]', normalized)
    
    # === iSCSI SESSION NORMALIZATION ===
    # Excel spec: SID (session ID) numbers change on reconnect — strip them
    if 'ISCSI' in section.upper() or 'iscsi' in parameter.lower():
        # iscsiadm session format: [SID] tcp:[PORTAL] ...
        normalized = re.sub(r'\[\d+\]', '[SID]', normalized)
        normalized = re.sub(r'tcp:\[\S+:\d+,\d+\]', 'tcp:[PORTAL]', normalized)
 
    # === MULTIPATH NORMALIZATION ===
    # Normalize multipath timestamps and path check times
    if 'multipath' in parameter.lower() or 'STORAGE' in section.upper():
        # Remove last checked timestamps
        normalized = re.sub(r'(?i)last check:\s+[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\s+\d{4}', 
                           'last check: [TIME]', normalized)
        normalized = re.sub(r'(?i)last check:\s+\d+\s+\w+\s+ago', 
                           'last check: [TIME] ago', normalized)
    
    # === SERVICE STATUS NORMALIZATION ===
    # For SysV services, reduce output to a canonical per-service state map.
    # PID values are irrelevant — only running/stopped/failed state matters.
    # "service --status-all" format: " [ + ]  svc-name" or " [ - ]  svc-name" or " [ ? ]  svc-name"
    # Only applies to 'service --status-all' output, NOT chkconfig which has different format.
    _is_sysv_status = ('service' in parameter.lower() and 'status' in parameter.lower())
    if _is_sysv_status:
        lines = normalized.split('\n')
        svc_states = {}
        for line in lines:
            line_s = line.strip()
            if not line_s:
                continue
            # SysV format: [ + ] svcname, [ - ] svcname, [ ? ] svcname
            m = re.match(r'\[\s*([+\-?])\s*\]\s+(\S+)', line_s)
            if m:
                marker, svc = m.group(1), m.group(2)
                state = {'+'  : 'running', '-': 'stopped', '?': 'unknown'}.get(marker, marker)
                svc_states[svc] = state
            else:
                # Non-table format: strip PIDs and trailing detail, keep the line
                line_s = re.sub(r'(?i)\(pid\s+\d+\)', '(pid [PID])', line_s)
                line_s = re.sub(r'(?i)\bpid:\s*\d+', 'pid: [PID]', line_s)
                line_s = re.sub(r'(?i)main\s+PID:\s*\d+', 'main PID: [PID]', line_s)
                line_s = re.sub(r'(?i)\s+is\s+running.*', ' is running', line_s)
                line_s = re.sub(r'(?i)\s+is\s+stopped.*', ' is stopped', line_s)
                # Use as-is for non-table output
                svc_states[line_s] = ''
        if svc_states:
            # Produce sorted canonical representation: "svcname: state"
            parts_out = []
            for svc in sorted(svc_states.keys()):
                st = svc_states[svc]
                parts_out.append('%s: %s' % (svc, st) if st else svc)
            normalized = '\n'.join(parts_out)
        else:
            # Fallback: just strip PIDs
            normalized = re.sub(r'(?i)\(pid\s+\d+\)', '(pid [PID])', normalized)
            normalized = re.sub(r'(?i)pid:\s*\d+', 'pid: [PID]', normalized)
            normalized = re.sub(r'(?i)main PID:\s*\d+', 'main PID: [PID]', normalized)
    
    # === AGENT NORMALIZATION ===
    # Reduce the entire output to a single canonical state word: running/stopped/not-found
    # Excel spec: ALL output (PID, memory, CPU, version, logs) is discarded — only state word kept.
    # IMPORTANT: scan the ORIGINAL output before global strip removes "Active:" line.
    if 'AGENT' in section.upper() or 'agent' in parameter.lower():
        state_word = None
        # Phase 1: scan original (un-normalised) output — catches systemctl "Active:" line
        for line in output.split('\n'):
            ls = line.strip()
            # Check for "unit not found" first
            if re.search(r'unit.*not.*found|no such unit', ls, re.IGNORECASE):
                state_word = 'not-found'; break
            # systemctl "Active: active (running)" or "Active: inactive (dead)" etc.
            m_active = re.search(
                r'\bActive:\s*(active|inactive|failed)\s*\(([^)]+)\)',
                ls, re.IGNORECASE)
            if m_active:
                main_st, sub_st = m_active.group(1).lower(), m_active.group(2).lower()
                if main_st == 'active' and sub_st in ('running', 'waiting'):
                    state_word = 'running'
                else:
                    state_word = 'stopped'
                break
            # Simpler active/running keyword match
            m_kw = re.search(
                r'\b(active\s+\(running\)|active\s+running|running|'
                r'active\s+\(dead\)|active\s+\(exited\)|inactive|stopped|'
                r'failed|exited|dead)\b',
                ls, re.IGNORECASE)
            if m_kw:
                raw = m_kw.group(1).lower()
                if 'running' in raw or raw == 'active (running)':
                    state_word = 'running'
                elif any(w in raw for w in ('inactive','stopped','failed','dead','exited')):
                    state_word = 'stopped'
                if state_word:
                    break
        # Phase 2: fallback — scan normalised text (service/ps fallback paths)
        if not state_word:
            for line in normalized.split('\n'):
                m = re.search(
                    r'\b(running|stopped|inactive|failed|exited|dead|not-found)\b',
                    line.strip(), re.IGNORECASE)
                if m:
                    raw = m.group(1).lower()
                    state_word = 'running' if raw == 'running' else (
                        'not-found' if raw == 'not-found' else 'stopped')
                    break
        normalized = state_word if state_word else 'unknown'
    
    # Remove specific uptime values but keep the format
    # Match: up 5 days, 3:24 → up [DURATION]
    normalized = re.sub(r'up\s+\d+\s+day[s]?,?\s+\d+:\d+', 'up [DURATION]', normalized)
    normalized = re.sub(r'up\s+\d+:\d+', 'up [DURATION]', normalized)
    normalized = re.sub(r'up\s+\d+\s+day[s]?', 'up [DURATION]', normalized)
    normalized = re.sub(r'up\s+\d+\s+min', 'up [DURATION]', normalized)
    normalized = re.sub(r'up\s+\d+\s+week[s]?', 'up [DURATION]', normalized)
    
    # Remove process IDs (PIDs) as they change between reboots
    # Match: PID 1234 or pid:1234 or (pid 1234)
    # Use inline flag (?i) for case-insensitive instead of flags= (Py2.7+)
    normalized = re.sub(r'(?i)\bpid[:\s]+\d+', 'pid [PID]', normalized)
    normalized = re.sub(r'(?i)\(pid\s+\d+\)', '(pid [PID])', normalized)
    normalized = re.sub(r'\b\d{3,6}\s+\d+\s+\d+\.\d+', '[PID] [PPID] [CPU]', normalized)  # ps output
    
    # Normalize load average (varies naturally)
    normalized = re.sub(r'load average:\s+\d+\.\d+,\s+\d+\.\d+,\s+\d+\.\d+', 
                       'load average: [LOAD]', normalized)
    
    # Normalize user count (may vary)
    normalized = re.sub(r'\d+\s+users?', '[N] users', normalized)
    
    return normalized
 
 
def outputs_functionally_different(pre_out, post_out, section, parameter):
    """Check if outputs are functionally different after normalization.
    Returns True if there's a meaningful change, False if changes are expected/cosmetic.
    
    For filesystem output, compares line-by-line and only shows changed lines."""
    
    # Normalize both outputs
    pre_norm = normalize_output(pre_out, section, parameter)
    post_norm = normalize_output(post_out, section, parameter)
    
    # If normalized outputs are identical, it's not a functional change
    if pre_norm == post_norm:
        return False
    
    # Check for time-dependent markers
    if pre_norm == '[TIME_DEPENDENT_VALUE]' and post_norm == '[TIME_DEPENDENT_VALUE]':
        return False
    
    # === FILESYSTEM SPECIAL HANDLING ===
    # For filesystem output, we want to show ONLY the lines that changed
    # Not the entire filesystem list
    if 'FILESYSTEM' in section.upper() or 'filesystem' in parameter.lower():
        pre_lines = pre_norm.split('\n')
        post_lines = post_norm.split('\n')
        
        # Find lines that are different
        changed_lines = []
        
        # Build a map of filesystem paths from each output
        pre_fs_map = {}
        post_fs_map = {}
        
        for line in pre_lines:
            line = line.strip()
            if not line or 'Filesystem' in line:
                continue
            # Extract key: any token starting with / (device or mountpoint)
            # len >= 1 so single-device lines (e.g. read-only mounts) are captured
            parts = line.split()
            if len(parts) >= 1:
                fs_path = None
                for part in parts:
                    if part.startswith('/'):
                        fs_path = part
                        break
                if fs_path:
                    pre_fs_map[fs_path] = line
        
        for line in post_lines:
            line = line.strip()
            if not line or 'Filesystem' in line:
                continue
            parts = line.split()
            if len(parts) >= 1:
                fs_path = None
                for part in parts:
                    if part.startswith('/'):
                        fs_path = part
                        break
                if fs_path:
                    post_fs_map[fs_path] = line
        
        # Find filesystems that changed
        for fs_path in set(list(pre_fs_map.keys()) + list(post_fs_map.keys())):
            pre_line = pre_fs_map.get(fs_path, '')
            post_line = post_fs_map.get(fs_path, '')
            
            if pre_line != post_line:
                changed_lines.append(fs_path)
        
        # If we have changed filesystems, it's a functional change
        if changed_lines:
            return True
        else:
            return False
 
    # === SysV SERVICE SPECIAL HANDLING ===
    # Normalized output is "svcname: state" lines (sorted).
    # Only flag as changed if at least one service's state actually changed.
    _is_sysv = 'service' in parameter.lower() and 'status' in parameter.lower()
    if _is_sysv:
        pre_svc = {}
        post_svc = {}
        for line in pre_norm.split('\n'):
            line = line.strip()
            if ':' in line:
                svc, _, st = line.partition(':')
                pre_svc[svc.strip()] = st.strip()
        for line in post_norm.split('\n'):
            line = line.strip()
            if ':' in line:
                svc, _, st = line.partition(':')
                post_svc[svc.strip()] = st.strip()
        all_svcs = set(list(pre_svc.keys()) + list(post_svc.keys()))
        for svc in all_svcs:
            if pre_svc.get(svc) != post_svc.get(svc):
                return True
        return False
    
    # For non-filesystem output, compare line by line
    pre_lines = set(pre_norm.split('\n'))
    post_lines = set(post_norm.split('\n'))
    
    # If only timestamps changed, not functional
    added = post_lines - pre_lines
    removed = pre_lines - post_lines
    
    # Filter out lines that only contain normalized markers
    meaningful_added = [l for l in added if l.strip() and not l.strip() == '[TIME_DEPENDENT_VALUE]']
    meaningful_removed = [l for l in removed if l.strip() and not l.strip() == '[TIME_DEPENDENT_VALUE]']
    
    # If no meaningful changes, return False
    if not meaningful_added and not meaningful_removed:
        return False
    
    return True
 
 
 
# ─────────────────────────────────────────────────────────────────────────────
# ACTION ADVICE ENGINE
# Maps (section, parameter, change_type, pre_output, post_output) → actionable
# text the sysadmin should immediately consider after the change window.
# ─────────────────────────────────────────────────────────────────────────────
 
 
# ─────────────────────────────────────────────────────────────────────────────
# SME / TRM escalation suffix — appended automatically for disruptive actions
# ─────────────────────────────────────────────────────────────────────────────
_SME_SUFFIX = (
    u'\n\n\u26a0\ufe0f  DISRUPTIVE ACTION \u2014 '
    u'Consult your SME (Subject Matter Expert) or TRM (Technical Recovery Manager) '
    u'BEFORE executing. Do NOT proceed without change-window approval and a validated rollback plan.'
)
 
# Controls whose remediation is potentially disruptive (escalation appended automatically)
_DISRUPTIVE_KEYS = frozenset([
    ('SYSTEM',      'Hostname'),
    ('SYSTEM',      'Kernel'),
    ('SYSTEM',      'Last reboot'),
    ('FILESYSTEMS', 'Filesystem usage (df -hP)'),
    ('FILESYSTEMS', 'Filesystem usage >=90%'),
    ('FILESYSTEMS', 'Read-only mounts'),
    ('FILESYSTEMS', 'Volume Group Consistency'),
    ('FILESYSTEMS', 'LVM lock files'),
    ('FILESYSTEMS', 'LVM LVs (lvs)'),
    ('FILESYSTEMS', 'LVM PVs (pvs)'),
    ('FILESYSTEMS', 'fstab entries (xfs/ext*)'),
    ('FILESYSTEMS', 'CIFS/SMB accessibility (ls -ltr)'),
    ('FILESYSTEMS', 'NFS reachability'),
    ('STORAGE',     'HBA/FC port status & WWPNs'),
    ('STORAGE',     'Thin-pool utilization'),
    ('STORAGE',     'Disk Status (storcli / perccli / ssacli / mdadm)'),
    ('STORAGE',     'Multipath status'),
    ('CLUSTERING',  'VCS cluster summary'),
    ('CLUSTERING',  'VCS service groups state'),
    ('NETWORKING',  'IP Address & Subnet'),
    ('NETWORKING',  'Default route & DNS + GW ping'),
    ('NETWORKING',  'NIC state DOWN'),
    ('NETWORKING',  'Bond health'),
    ('NETWORKING',  'Team health'),
    ('HARDWARE',    'Kernel/hardware errors today'),
    ('HARDWARE',    'Syslog hardware errors'),
    ('ISCSI',       'iscsid service status'),
    ('ISCSI',       'iSCSI sessions'),
    ('SECURITY',    'SELinux mode'),
    ('SECURITY',    'Auditd state'),
    ('SECURITY',    'PATH writable dirs'),
    ('PROCESSES',   'Zombie processes'),
    ('NTP',         'NTP/Chrony sync status'),
    ('NTP',         'NTP sync status (ntpq)'),
    ('PATCHING',    'Reboot required'),
    ('AGENTS',      'SentinelOne'),
    ('AGENTS',      'Splunk / SplunkForwarder'),
    ('AGENTS',      'Dynatrace OneAgent'),
    ('AGENTS',      'IBM UCD Agent'),
])
 
# ─────────────────────────────────────────────────────────────────────────────
# ACTION ADVICE ENGINE  — v5 — covers ALL 63 controls per Control Deep-Dive sheet
# Format: (severity, advice_text) — _SME_SUFFIX appended automatically for
# disruptive keys by get_action_advice().
# ─────────────────────────────────────────────────────────────────────────────
_ADVICE = {
 
    # ── SYSTEM ───────────────────────────────────────────────────────────────
    ('SYSTEM', 'Hostname'): {
        'changed': ('CRITICAL',
            'Hostname changed - server may have been renamed or the wrong host was checked. '
            'Verify: hostname -f; check /etc/hostname and /etc/hosts. '
            'Update DNS A-record, CMDB, monitoring targets, and SSL certificate SANs.'),
    },
    ('SYSTEM', 'OS Release'): {
        'changed': ('WARNING',
            'OS release string changed - may indicate OS upgrade or /etc/os-release modification. '
            'Verify: cat /etc/os-release; cat /etc/redhat-release. '
            'Confirm upgrade was planned; check kernel and package compatibility.'),
    },
    ('SYSTEM', 'Kernel'): {
        'changed': ('WARNING',
            'Kernel version changed - patch applied or default boot entry changed. '
            'Verify active kernel: uname -r; check GRUB default: grub2-editenv list. '
            'System must reboot to activate new kernel - confirm reboot is scheduled.'),
    },
    ('SYSTEM', 'Last reboot'): {
        'changed': ('CRITICAL',
            'System rebooted during change window - verify this was planned. '
            'Investigate: last reboot; journalctl -b -1 | tail -50; '
            'grep -i "shutdown\\|reboot\\|panic" /var/log/messages. '
            'Confirm all services recovered: systemctl --failed --no-pager.'),
    },
    ('SYSTEM', 'Virtualization'): {
        'changed': ('WARNING',
            'Virtualisation type changed - VM may have been migrated or P2V performed. '
            'Verify: virt-what; systemd-detect-virt. Update asset inventory and CMDB.'),
    },
    ('SYSTEM', 'Manufacturer / Serial'): {
        'changed': ('WARNING',
            'Hardware manufacturer or serial number changed - hardware replacement or VM reconfiguration. '
            'Verify: dmidecode -s system-serial-number; dmidecode -s system-manufacturer. '
            'Update CMDB serial records and physical asset tags.'),
    },
 
    # ── FILESYSTEMS ──────────────────────────────────────────────────────────
    ('FILESYSTEMS', 'All mounted filesystems'): {
        'missing': ('CRITICAL',
            'Mount point disappeared in POST - filesystem failed to mount or was unmounted. '
            'Check: mount | grep <device>; dmesg | grep -i "mount\\|error\\|failed". '
            'Remount: mount <mountpoint>. Verify /etc/fstab UUID with: blkid.'),
        'new': ('WARNING',
            'New unexpected mount point appeared in POST. '
            'Verify: mount | grep <device>. Check autofs, /etc/fstab, and admin activity logs.'),
    },
    ('FILESYSTEMS', 'Filesystem usage (df -hP)'): {
        'grew': ('WARNING',
            'Filesystem usage increased. Find consumers: du -sh /* 2>/dev/null | sort -rh | head -20. '
            'Check log rotation: logrotate -f /etc/logrotate.conf. '
            'Extend if needed: lvextend -r -L +<size> <lv>.'),
        'critical': ('CRITICAL',
            'Filesystem at or near 100% - services will fail. '
            'Immediate: du -sh /* 2>/dev/null | sort -rh | head -20. '
            'Free space or extend: lvextend -r -L +<size> <lv> then resize2fs/xfs_growfs.'),
    },
    ('FILESYSTEMS', 'Inode utilization (df -Pi)'): {
        'changed': ('WARNING',
            'Inode utilisation changed - risk of exhaustion (services fail even with free disk space). '
            'Find inode consumers: find <mountpoint> -xdev -printf "%h\\n" | sort | uniq -c | sort -rn | head. '
            'Clean temp files: find /tmp /var/tmp -mtime +7 -type f -delete.'),
    },
    ('FILESYSTEMS', 'fstab entries (xfs/ext*)'): {
        'changed': ('WARNING',
            'fstab entry changed - mount options or UUID modified. '
            'Dry-run mount test: mount -fav. '
            'Verify UUID: blkid | grep <device>. Test boot: dracut -f if initramfs update needed.'),
    },
    ('FILESYSTEMS', 'fstab entries mounted'): {
        'missing': ('CRITICAL',
            'fstab entry not mounted - filesystem failed at boot or was manually unmounted. '
            'Check: dmesg | grep -i "mount\\|failed\\|error"; journalctl -k | tail -30. '
            'Remount all: mount -a. Verify fstab UUID: blkid.'),
    },
    ('FILESYSTEMS', 'Filesystem usage >=90%'): {
        'new_entry': ('CRITICAL',
            'Filesystem newly crossed 90% threshold during change window. '
            'Immediate: du -sh /* 2>/dev/null | sort -rh | head -20. '
            'Rotate logs: logrotate -f /etc/logrotate.conf. '
            'Extend LV: lvextend -r -L +<size> <lv>.'),
        'cleared': ('INFO',
            'Filesystem dropped below 90% threshold - capacity pressure relieved. '
            'Monitor: df -hP; confirm log rotation policy is active.'),
    },
    ('FILESYSTEMS', 'Read-only mounts'): {
        'new_entry': ('CRITICAL',
            'Filesystem remounted READ-ONLY - kernel detected I/O errors or corruption. '
            'DO NOT write to this filesystem. '
            'Check: dmesg | grep -i "error\\|remount\\|readonly"; smartctl -a <device>. '
            'Inspect (read-only): fsck -n <device> ONLY after umount.'),
    },
    ('FILESYSTEMS', 'Volume Group Consistency'): {
        'changed': ('CRITICAL',
            'LVM Volume Group consistency check failed - metadata corruption possible. '
            'Inspect: vgscan --mknodes; pvck --dump headers <pv>. '
            'DO NOT run vgreduce or vgextend until consistency is confirmed.'),
    },
    ('FILESYSTEMS', 'LVM lock files'): {
        'changed': ('WARNING',
            'Stale LVM lock file detected - crashed LVM operation or multi-host conflict. '
            'Check no other node holds the lock: lvmlockctl --info. '
            'Remove carefully: lvmlockctl --kill; then run vgscan.'),
    },
    ('FILESYSTEMS', 'LVM VGs (vgs)'): {
        'changed': ('WARNING',
            'LVM Volume Group attributes changed - size, free extents, or flags differ. '
            'Inspect: vgdisplay <vg>; vgs -o+pv_name,lv_name. '
            'Confirm if PV was added/removed or VG was extended.'),
    },
    ('FILESYSTEMS', 'LVM LVs (lvs)'): {
        'changed': ('WARNING',
            'LVM Logical Volume attributes changed - size, type, pool, or flags differ. '
            'Inspect: lvdisplay <lv>; lvs -o+devices. '
            'If size grew: confirm resize2fs or xfs_growfs was run to expand filesystem.'),
    },
    ('FILESYSTEMS', 'LVM PVs (pvs)'): {
        'changed': ('CRITICAL',
            'LVM Physical Volume missing or changed - disk failure or hot-swap event. '
            'Check: pvdisplay; pvs; dmesg | grep -i "error\\|i/o\\|offline". '
            'DO NOT run vgreduce until data integrity and redundancy are confirmed.'),
    },
    ('FILESYSTEMS', 'NFS mounts inventory'): {
        'changed': ('WARNING',
            'NFS mount added or removed. '
            'Verify: showmount -e <server>; mount | grep nfs. '
            'Check /etc/exports on NFS server and autofs config.'),
    },
    ('FILESYSTEMS', 'CIFS/SMB mounts inventory'): {
        'changed': ('WARNING',
            'CIFS/SMB share mount changed. Verify: mount | grep cifs. '
            'Check /etc/fstab CIFS entries and credentials file permissions.'),
    },
    ('FILESYSTEMS', 'CIFS/SMB accessibility (ls -ltr)'): {
        'hung': ('CRITICAL',
            'CIFS mount is hung — kernel CIFS driver waiting for an unreachable server. '
            'Any process accessing the mount will block indefinitely. '
            'Test: ping <server>; smbclient -L //<server> -N. '
            'Force lazy unmount: umount -l <mountpoint>. '
            'Check SMB on server: systemctl status smb; netstat -tlnp | grep 445. '
            'Remount only after server is confirmed reachable.'),
        'error': ('WARNING',
            'CIFS mount exists but ls -ltr failed — possible causes: '
            'permission denied, share removed, credentials expired, or mount point gone. '
            'Check: mount | grep cifs; smbclient //<server>/<share> -U <user>. '
            'Review: /var/log/messages | grep cifs; dmesg | grep CIFS.'),
    },
    ('FILESYSTEMS', 'NFS reachability'): {
        'fail': ('WARNING',
            'NFS server unreachable — stale mounts may cause I/O hang. '
            'Test: ping <server>; showmount -e <server>; telnet <server> 2049. '
            'Check firewall: iptables -L -n | grep 2049. '
            'Force unmount stale: umount -l <mountpoint> then remount after server is reachable. '
            'Review: /var/log/messages | grep nfs; dmesg | grep nfs.'),
    },
 
    # ── STORAGE ──────────────────────────────────────────────────────────────
    ('STORAGE', 'HBA/FC port status & WWPNs'): {
        'offline': ('CRITICAL',
            'HBA/FC port went OFFLINE - zoning, cabling, or SFP failure. '
            'Check: cat /sys/class/fc_host/hostX/port_state; systool -c fc_host -v | grep port_state. '
            'Verify SAN zoning on switch. Reseat SFP and check cable.'),
        'changed': ('WARNING',
            'HBA WWPN or link speed changed. '
            'Verify: systool -c fc_host -v | grep port_name. '
            'Confirm zoning on SAN switch still matches the new WWPN.'),
    },
    ('STORAGE', 'Thin-pool utilization'): {
        'critical': ('CRITICAL',
            'Thin-pool data%% or metadata%% critically high - risk of data loss on thin volumes. '
            'Extend pool: lvextend -L +<size> <vg>/<pool_lv>. '
            'Extend metadata: lvextend --poolmetadatasize +<size> <vg>/<pool_lv>.'),
        'grew': ('WARNING',
            'Thin-pool utilisation grew during change window. '
            'Monitor: lvdisplay; watch thin-pool usage growth rate: '
            'lvs --noheadings -o data_percent,metadata_percent <pool>.'),
    },
    ('STORAGE', 'Disk Status (storcli / perccli / ssacli / mdadm)'): {
        'degraded': ('CRITICAL',
            'RAID drive DEGRADED or FAILED - data protection lost. '
            'Check: storcli /c0 show; mdadm --detail /dev/md0. '
            'Identify drive: storcli /c0/eX/sY show; check physical drive LED. '
            'Initiate rebuild if hot spare is available.'),
        'rebuild': ('WARNING',
            'RAID rebuild in progress - array is temporarily unprotected. '
            'Monitor: cat /proc/mdstat; storcli /c0 show. '
            'Avoid I/O-intensive operations during rebuild.'),
    },
    ('STORAGE', 'Multipath status'): {
        'failed': ('CRITICAL',
            'Multipath path FAILED - SAN path lost, I/O on reduced path count. '
            'Check: multipath -ll; multipathd show topology. '
            'Rescan HBA: echo 1 > /sys/class/scsi_host/hostX/scan. '
            'Check FC switch port, zoning, and cable to failed path.'),
        'degraded': ('WARNING',
            'Multipath path DEGRADED (ghost/shaky) - intermittent path issues. '
            'Monitor: multipathd show paths; multipath -ll. '
            'Check cable, SFP, and switch port error counters on affected path.'),
    },
 
    # ── CLUSTERING ───────────────────────────────────────────────────────────
    ('CLUSTERING', 'Veritas DG version'): {
        'changed': ('WARNING',
            'Veritas Disk Group version changed - DG upgraded or imported from another system. '
            'Verify: vxdg list; vxdg -g <dg> listmedia. '
            'Check all cluster nodes support the new DG version.'),
    },
    ('CLUSTERING', 'VCS cluster summary'): {
        'faulted': ('CRITICAL',
            'VCS cluster node FAULTED - services may have failed over. '
            'Check: hastatus -sum; hasys -state. '
            'Review: /var/VRTSvcs/log/engine_A.log. '
            'DO NOT perform manual failover without confirming application state.'),
        'changed': ('WARNING',
            'VCS cluster state changed - GAB port or LLT link count changed. '
            'Verify: gabconfig -a; lltstat -nvv. '
            'Check for split-brain: hasys -state on ALL nodes simultaneously.'),
    },
    ('CLUSTERING', 'VCS service groups state'): {
        'faulted': ('CRITICAL',
            'VCS service group FAULTED - application may be down on all nodes. '
            'Check: hagrp -state <sg>; hares -state. '
            'Clear fault ONLY after fixing root cause: hares -clear <res> -sys <node>.'),
        'offline': ('WARNING',
            'VCS service group OFFLINE. '
            'Confirm if intentional: hagrp -state <sg>. '
            'Bring online if planned: hagrp -online <sg> -sys <node>.'),
    },
 
    # ── NETWORKING ───────────────────────────────────────────────────────────
    ('NETWORKING', 'IP Address & Subnet'): {
        'changed': ('CRITICAL',
            'IP address or subnet changed - connectivity impact on all dependent services. '
            'Verify: ip addr show. '
            'Update DNS, load balancer VIP, firewall rules, monitoring, /etc/hosts on peers.'),
    },
    ('NETWORKING', 'Default route & DNS + GW ping'): {
        'route': ('CRITICAL',
            'Default route missing or changed - all outbound connectivity affected. '
            'Check: ip route show; ip route get 8.8.8.8. '
            'Restore: ip route add default via <gw> dev <iface>. '
            'Check NM: nmcli con show <conn> | grep ipv4.gateway.'),
        'dns': ('WARNING',
            'DNS resolver changed - name resolution may fail. '
            'Test: dig @<new-ns> google.com; cat /etc/resolv.conf.'),
        'gw': ('WARNING',
            'Gateway unreachable - outbound traffic may be impacted. '
            'Verify: ping <gw>; arping -I <iface> <gw>. '
            'Check switch port and VLAN configuration.'),
    },
    ('NETWORKING', 'Bond health'): {
        'slave_down': ('CRITICAL',
            'Bond slave interface DOWN - network redundancy lost. '
            'Check: cat /proc/net/bonding/<bond>; ethtool <slave>. '
            'Verify switch port: check spanning tree, LACP negotiation, and cable.'),
        'failover': ('WARNING',
            'Bond active slave changed - failover occurred. '
            'Investigate original primary: ethtool <primary_slave>; dmesg | grep <slave>. '
            'Check switch port, SFP, and cable on original primary.'),
    },
    ('NETWORKING', 'Team health'): {
        'link_down': ('CRITICAL',
            'Team runner link DOWN - redundancy lost or service impacted. '
            'Check: teamdctl <dev> state; ethtool <port>. '
            'Verify switch port config, LACP, and cable.'),
        'changed': ('WARNING',
            'Team health state changed. '
            'Review: teamdctl <dev> state json; ip link show <dev>.'),
    },
    ('NETWORKING', 'NIC state DOWN'): {
        'down': ('CRITICAL',
            'Network interface newly DOWN - connectivity loss or bond/team redundancy reduced. '
            'Bring up: ip link set <iface> up. '
            'Check: dmesg | grep <iface>; ethtool <iface>. '
            'Inspect cable, SFP, and switch port. Check bond/team membership.'),
    },
    ('NETWORKING', 'NIC counters (MTU/link state)'): {
        'mtu': ('WARNING',
            'MTU changed - jumbo frames may break or path MTU mismatch can cause silent drops. '
            'Verify: ip link show <iface>. Confirm switch port MTU matches.'),
        'state': ('WARNING',
            'Interface state flags changed. '
            'Check: ip link show <iface>; ethtool <iface>. '
            'Confirm interface was not removed from bond or team.'),
    },
    ('NETWORKING', 'CRC Errors on interfaces'): {
        'errors': ('WARNING',
            'CRC/frame errors appeared - cable quality or SFP degradation. '
            'Check: ethtool -S <iface> | grep -i "error\\|crc". '
            'Inspect cable, SFP, and switch port error counters.'),
    },
 
    # ── NTP ──────────────────────────────────────────────────────────────────
    ('NTP', 'NTP/Chrony sync status'): {
        'offset_crit': ('CRITICAL',
            'NTP offset CRITICAL (>500ms) - clock skew may cause auth failures and log corruption. '
            'Check reachability: chronyc sources -v; ping <ntp-server>. '
            'Verify firewall: firewall-cmd --list-all | grep 123. '
            'Step clock (maintenance window only): chronyc makestep.'),
        'offset_warn': ('WARNING',
            'NTP offset degraded (WARN bucket). '
            'Monitor: chronyc tracking | grep "System time". '
            'Check network path to NTP server and verify UDP 123 is open.'),
        'ref_changed': ('WARNING',
            'NTP reference server changed - sync source switched. '
            'Verify new source is approved: chronyc tracking; cat /etc/chrony.conf.'),
        'leap': ('WARNING',
            'NTP Leap status changed - leap second event or sync disruption. '
            'Check: chronyc tracking | grep Leap; timedatectl status.'),
    },
    ('NTP', 'Chrony sources'): {
        'unreachable': ('WARNING',
            'Chrony NTP peer UNREACHABLE (reach=0) - no packets received. '
            'Test: ping <ntp-server>; nc -zuv <ntp-server> 123. '
            'Check firewall: iptables -L -n | grep 123.'),
        'degraded': ('WARNING',
            'Chrony NTP peer reach DEGRADED - intermittent packet loss. '
            'Monitor: chronyc sources -v (watch reach value). '
            'Check network path quality for UDP 123.'),
        'changed': ('WARNING',
            'Chrony source server changed - peer added/removed or selection marker changed. '
            'Verify approved servers: cat /etc/chrony.conf; chronyc sources -v.'),
    },
    ('NTP', 'NTP sync status (ntpq)'): {
        'offset_crit': ('CRITICAL',
            'NTP offset CRITICAL (>=500ms) - significant clock skew. '
            'Force resync (maintenance window only): ntpd -gq; systemctl restart ntpd. '
            'Check time on the NTP server itself.'),
        'unreachable': ('WARNING',
            'NTP peer UNREACHABLE (reach=0) - no poll responses received. '
            'Test: ntpq -pn; ping <ntp-server>; check firewall on UDP 123.'),
        'degraded': ('WARNING',
            'NTP peer reach DEGRADED - packet loss to NTP server. '
            'Monitor: ntpq -pn; ntpstat. Check network path and firewall on UDP 123.'),
    },
 
    # ── HARDWARE ─────────────────────────────────────────────────────────────
    ('HARDWARE', 'Kernel/hardware errors today'): {
        'mce': ('CRITICAL',
            'Machine Check Exception (MCE) detected - CPU or memory hardware fault. '
            'Review: mcelog --client; journalctl -k | grep -i mce. '
            'Escalate immediately to hardware vendor - do not defer MCE errors.'),
        'edac': ('WARNING',
            'EDAC memory error detected - correctable errors indicate failing DIMM. '
            'Check: edac-util -s 4; journalctl -k | grep -i edac. '
            'Schedule DIMM replacement during next maintenance window.'),
        'io_error': ('CRITICAL',
            'Disk I/O error in kernel log - storage path failure or disk fault. '
            'Check: dmesg | grep -i "i/o error\\|blk_update_request\\|ata"; smartctl -a <device>. '
            'DO NOT write to affected filesystem until storage health is confirmed.'),
        'generic': ('WARNING',
            'Hardware error in kernel log. '
            'Review: journalctl -k --since today | grep -i "error\\|fail\\|mce\\|edac". '
            'Classify and escalate if hardware fault is suspected.'),
    },
    ('HARDWARE', 'Syslog hardware errors'): {
        'new_error': ('WARNING',
            'New hardware error in syslog (/var/log/messages). '
            'Review: grep -i "hardware\\|mce\\|edac\\|i/o error" /var/log/messages | tail -50. '
            'Escalate MCE, EDAC uncorrectable, or disk I/O errors immediately.'),
    },
 
    # ── ISCSI ────────────────────────────────────────────────────────────────
    ('ISCSI', 'iscsid service status'): {
        'stopped': ('CRITICAL',
            'iscsid service STOPPED - all iSCSI storage targets disconnected. '
            'Restart: systemctl start iscsid; systemctl start iscsi. '
            'Verify targets reconnected: iscsiadm -m session. '
            'Check: journalctl -u iscsid -n 50 for disconnect cause.'),
    },
    ('ISCSI', 'iSCSI sessions'): {
        'lost': ('CRITICAL',
            'iSCSI session LOST - storage target disconnected, filesystem may be unavailable. '
            'Check: iscsiadm -m session; iscsiadm -m discovery -t st -p <target-ip>. '
            'Verify target reachable: ping <target-ip>.'),
        'new': ('INFO',
            'New iSCSI session established. '
            'Verify it was planned: iscsiadm -m session.'),
    },
 
    # ── BACKUP ───────────────────────────────────────────────────────────────
    ('BACKUP', 'System Backup Status'): {
        'failed': ('CRITICAL',
            'Backup job FAILED or MISSED during change window - system unprotected. '
            'Check agent logs and re-run backup. '
            'Report to backup team; confirm next scheduled backup succeeds.'),
        'changed': ('WARNING',
            'Backup status changed. '
            'Verify backup completed successfully before further changes.'),
    },
 
    # ── SECURITY ─────────────────────────────────────────────────────────────
    ('SECURITY', 'Auditd state'): {
        'stopped': ('CRITICAL',
            'auditd service STOPPED - compliance audit logging halted. '
            'Restart immediately: service auditd start; systemctl start auditd. '
            'Verify: ausearch -ts recent | tail -20; auditctl -l. '
            'Report gap to security/compliance team - audit trail interruption must be documented.'),
        'changed': ('INFO',
            'auditd service state changed. '
            'Verify auditd is running: service auditd status. '
            'Confirm rules intact: auditctl -l.'),
    },
    ('SECURITY', 'Audit filesystem headroom'): {
        'high': ('WARNING',
            'Audit partition approaching full - auditd may halt logging or freeze system. '
            'Rotate logs: service auditd rotate. '
            'Adjust /etc/audit/auditd.conf: max_log_file_action = ROTATE; num_logs = 10.'),
    },
    ('SECURITY', 'PATH writable dirs'): {
        'new_entry': ('CRITICAL',
            'World-writable or group-writable directory appeared in PATH - privilege escalation risk. '
            'Remove write permission: chmod o-w <dir>. '
            'Identify who added it: find <dir> -newer /tmp -ls; last; who. '
            'Check for malicious scripts: ls -la <dir>.'),
    },
    ('SECURITY', 'SELinux mode'): {
        'permissive': ('CRITICAL',
            'SELinux set to PERMISSIVE - enforcement disabled, all denials permitted. '
            'Re-enable: setenforce 1. '
            'Make permanent: sed -i s/SELINUX=permissive/SELINUX=enforcing/ /etc/selinux/config. '
            'Investigate why it was disabled; report to security team.'),
        'disabled': ('CRITICAL',
            'SELinux DISABLED - reboot required to re-enable; security posture severely degraded. '
            'Set SELINUX=enforcing in /etc/selinux/config. Schedule reboot. Report to security team.'),
        'enforcing': ('INFO',
            'SELinux changed to ENFORCING. '
            'Monitor for new AVC denials: ausearch -m avc -ts recent | audit2why.'),
    },
    ('SECURITY', 'SELinux AVCs (today)'): {
        'new_denials': ('WARNING',
            'New SELinux AVC denial type appeared POST-change. '
            'Review: ausearch -m avc -ts recent | audit2why. '
            'If expected: audit2allow -a | audit2module -a -M custom_pol; semodule -i custom_pol.pp. '
            'If unexpected: investigate - may indicate intrusion attempt.'),
    },
    ('SECURITY', 'SSHD effective crypto'): {
        'weakened': ('CRITICAL',
            'Weak cipher or MAC algorithm added to SSH negotiated list - security regression. '
            'Review: sshd -T | grep -E "ciphers|macs|kexalgorithms". '
            'Update crypto policy: update-crypto-policies --set FUTURE (RHEL 8+). '
            'Reload sshd: systemctl reload sshd.'),
        'changed': ('WARNING',
            'SSH negotiated algorithms changed. '
            'Verify change aligns with security hardening policy. '
            'Review: sshd -T | grep -E "ciphers|macs|kexalgorithms".'),
    },
    ('SECURITY', 'SSHD config crypto lines'): {
        'changed': ('WARNING',
            'sshd_config Ciphers/MACs/KexAlgorithms changed - hardening or unauthorised edit. '
            'Review: diff /etc/ssh/sshd_config /etc/ssh/sshd_config.rpmsave. '
            'Test config: sshd -t. Reload: systemctl reload sshd.'),
    },
 
    # ── PROCESSES ────────────────────────────────────────────────────────────
    ('PROCESSES', 'Zombie processes'): {
        'new_zombie': ('WARNING',
            'New zombie process appeared - parent process not reaping its child. '
            "Find parent: ps -eo pid,ppid,stat,comm | awk '$3~/Z/'. "
            'Check parent health: ps -p <PPID> -o pid,stat,comm,cmd. '
            'If parent hung: kill -SIGCHLD <PPID>. If unresponsive: restart parent service.'),
    },
 
    # ── SERVICES ─────────────────────────────────────────────────────────────
    ('SERVICES', 'Service status (SysV)'): {
        'stopped': ('WARNING',
            'Service changed to STOPPED state. '
            'Review: service <n> status; journalctl -u <n> -n 50. '
            'Check crash: journalctl -u <n> --since "1 hour ago" | grep -i "error\\|fail". '
            'Restart: service <n> start.'),
        'started': ('INFO',
            'Service changed to RUNNING state. '
            'Verify it was planned: service <n> status.'),
    },
    ('SERVICES', 'Chkconfig list'): {
        'changed': ('WARNING',
            'Chkconfig runlevel on/off setting changed. '
            'Verify change was planned: chkconfig --list <n>. '
            'Correct if wrong: chkconfig <n> on/off.'),
    },
 
    # ── PATCHING ─────────────────────────────────────────────────────────────
    ('PATCHING', 'Available patches (count)'): {
        'increased': ('WARNING',
            'New patches available - CVEs may have been published. '
            'Review: yum updateinfo list security; yum check-update. '
            'Schedule patch window if critical CVE patches are available.'),
        'decreased': ('INFO',
            'Fewer patches available - patches were applied or advisories withdrawn. '
            'Verify: rpm -qa --last | head -20.'),
    },
    ('PATCHING', 'Security patches (count)'): {
        'increased': ('CRITICAL',
            'New SECURITY patches available - active CVE risk. '
            'Review immediately: yum updateinfo list security; yum updateinfo --security list. '
            'Apply critical patches in next change window.'),
    },
    ('PATCHING', 'Last 20 installed packages'): {
        'installed': ('INFO',
            'Packages installed during change window. '
            'Verify against change request: rpm -qi <pkg>; rpm -qR <pkg> for dependencies.'),
        'removed': ('WARNING',
            'Package removed - verify it was planned. '
            'Check dependencies: rpm -q --whatrequires <pkg>. '
            'Reinstall if incorrect: yum install <pkg>.'),
    },
    ('PATCHING', 'Reboot required'): {
        'required': ('WARNING',
            'Reboot required - kernel or glibc updated but changes not yet active. '
            'Schedule reboot: shutdown -r +60 "Rebooting for patch". '
            'After reboot: verify uname -r and check systemctl --failed --no-pager.'),
    },
    ('PATCHING', 'RPM verification'): {
        'binary': ('WARNING',
            'rpm -Va found modified binary or library (no "c" config flag). '
            'Investigate: rpm -V <package>; check file: rpm -qf <changed_file>. '
            'If compromised: reinstall: yum reinstall <package>.'),
        'config': ('INFO',
            'rpm -Va found modified config file ("c" flag) - expected after config changes. '
            'Review: diff <file> <file>.rpmsave. Confirm modification was intentional.'),
    },
 
    # ── AGENTS ───────────────────────────────────────────────────────────────
    ('AGENTS', 'SentinelOne'): {
        'stopped': ('CRITICAL',
            'SentinelOne EDR agent STOPPED - endpoint protection disabled, security posture at risk. '
            'Restart: systemctl start sentinelone; service sentinelone start. '
            'Check: /opt/sentinelone/log/agent.log; verify license validity. '
            'Report immediately to security team - compliance breach while agent is down.'),
    },
    ('AGENTS', 'Splunk / SplunkForwarder'): {
        'stopped': ('WARNING',
            'Splunk Universal Forwarder STOPPED - log forwarding to SIEM interrupted. '
            'Restart: $SPLUNK_HOME/bin/splunk start; service SplunkForwarder start. '
            'Check: $SPLUNK_HOME/var/log/splunk/splunkd.log.'),
    },
    ('AGENTS', 'Dynatrace OneAgent'): {
        'stopped': ('WARNING',
            'Dynatrace OneAgent STOPPED - APM monitoring and infrastructure metrics lost. '
            'Restart: systemctl start oneagent; /opt/dynatrace/oneagent/agent/startup.sh. '
            'Verify in Dynatrace console that agent comes online.'),
    },
    ('AGENTS', 'IBM UCD Agent'): {
        'stopped': ('WARNING',
            'IBM UrbanCode Deploy agent STOPPED - automated deployments will fail. '
            'Restart: <UCD_HOME>/bin/agent start. '
            'Check: <UCD_HOME>/var/log/agent.out.'),
    },
}
 
 
def get_action_advice(section, parameter, ch, pre_out, post_out):
    """Return (severity_label, advice_text) for a changed parameter, or None.
 
    Covers all 63 controls from the Control Deep-Dive sheet.
    Automatically appends SME/TRM escalation suffix for disruptive actions.
    """
    key      = (section, parameter)
    rules    = _ADVICE.get(key)
    pre_low  = (pre_out  or u'').lower()
    post_low = (post_out or u'').lower()
    result   = None   # (severity, text) | None
 
    # ── SYSTEM ───────────────────────────────────────────────────────────────
    if key == ('SYSTEM', 'Hostname'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('SYSTEM', 'OS Release'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('SYSTEM', 'Kernel'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('SYSTEM', 'Last reboot'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('SYSTEM', 'Virtualization'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('SYSTEM', 'Manufacturer / Serial'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    # ── FILESYSTEMS ──────────────────────────────────────────────────────────
    elif key == ('FILESYSTEMS', 'All mounted filesystems'):
        if ch == 'MISSING_IN_POST':
            result = (rules or {}).get('missing')
        elif ch in ('NEW_IN_POST', 'CHANGED_OUTPUT'):
            result = (rules or {}).get('new')
 
    elif key == ('FILESYSTEMS', 'Filesystem usage (df -hP)'):
        if ch != 'NOCHANGE':
            # Extract highest usage % from pre and post to detect direction & severity
            pre_pcts  = [int(p) for p in re.findall(r'(\d+)%', pre_out  or '') if int(p) <= 100]
            post_pcts = [int(p) for p in re.findall(r'(\d+)%', post_out or '') if int(p) <= 100]
            pre_max   = max(pre_pcts)  if pre_pcts  else 0
            post_max  = max(post_pcts) if post_pcts else 0
            if post_max >= 95:
                result = (rules or {}).get('critical')
            elif post_max > pre_max:
                # Usage genuinely grew
                result = (rules or {}).get('grew')
            # If post_max <= pre_max but still CHANGED_OUTPUT, it's a cosmetic diff
            # (column padding / minor sub-human-unit fluctuation) — show no advice
 
    elif key == ('FILESYSTEMS', 'Inode utilization (df -Pi)'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('FILESYSTEMS', 'fstab entries (xfs/ext*)'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('FILESYSTEMS', 'fstab entries mounted'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('missing')
 
    elif key == ('FILESYSTEMS', 'Filesystem usage >=90%'):
        if ch != 'NOCHANGE':
            post_s = (post_out or '').strip().lower()
            if not post_s or 'none' in post_s or 'no filesystem' in post_s:
                result = (rules or {}).get('cleared')
            elif post_s:
                result = (rules or {}).get('new_entry')
 
    elif key == ('FILESYSTEMS', 'Read-only mounts'):
        if ch != 'NOCHANGE':
            post_s = (post_out or '').strip().lower()
            if post_s and 'no ' not in post_s and 'none' not in post_s:
                result = (rules or {}).get('new_entry')
 
    elif key == ('FILESYSTEMS', 'Volume Group Consistency'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('FILESYSTEMS', 'LVM lock files'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('FILESYSTEMS', 'LVM VGs (vgs)'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('FILESYSTEMS', 'LVM LVs (lvs)'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('FILESYSTEMS', 'LVM PVs (pvs)'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('FILESYSTEMS', 'NFS mounts inventory'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('FILESYSTEMS', 'CIFS/SMB mounts inventory'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('FILESYSTEMS', 'CIFS/SMB accessibility (ls -ltr)'):
        if ch != 'NOCHANGE':
            if any(w in post_low for w in ('hung', 'timed out', 'unreachable', 'stale')):
                result = (rules or {}).get('hung')
            else:
                result = (rules or {}).get('error')
 
    elif key == ('FILESYSTEMS', 'NFS reachability'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('fail')
 
    # ── STORAGE ──────────────────────────────────────────────────────────────
    elif key == ('STORAGE', 'HBA/FC port status & WWPNs'):
        if any(w in post_low for w in ('offline', 'link down', 'not present', 'link failure')):
            result = (rules or {}).get('offline')
        elif ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('STORAGE', 'Thin-pool utilization'):
        m_pct = re.search(r'(\d+)%', post_low)
        pct = int(m_pct.group(1)) if m_pct else 0
        if pct >= 80:
            result = (rules or {}).get('critical')
        elif ch != 'NOCHANGE':
            result = (rules or {}).get('grew')
 
    elif key == ('STORAGE', 'Disk Status (storcli / perccli / ssacli / mdadm)'):
        if any(w in post_low for w in ('degraded', 'failed', 'missing', 'offline', 'unconfigured bad')):
            result = (rules or {}).get('degraded')
        elif any(w in post_low for w in ('rebuild', 'rebuilding')):
            result = (rules or {}).get('rebuild')
 
    elif key == ('STORAGE', 'Multipath status'):
        if any(w in post_low for w in ('failed', 'faulty')):
            result = (rules or {}).get('failed')
        elif any(w in post_low for w in ('ghost', 'shaky', 'marginal')):
            result = (rules or {}).get('degraded')
        elif ch != 'NOCHANGE':
            result = (rules or {}).get('degraded')
 
    # ── CLUSTERING ───────────────────────────────────────────────────────────
    elif key == ('CLUSTERING', 'Veritas DG version'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('CLUSTERING', 'VCS cluster summary'):
        if any(w in post_low for w in ('faulted', 'fault', 'exited', 'panic')):
            result = (rules or {}).get('faulted')
        elif ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('CLUSTERING', 'VCS service groups state'):
        if any(w in post_low for w in ('faulted', 'fault')):
            result = (rules or {}).get('faulted')
        elif 'offline' in post_low:
            result = (rules or {}).get('offline')
 
    # ── NETWORKING ───────────────────────────────────────────────────────────
    elif key == ('NETWORKING', 'IP Address & Subnet'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('NETWORKING', 'Default route & DNS + GW ping'):
        if ch != 'NOCHANGE':
            if any(w in post_low for w in ('no route', 'no default', 'missing route', 'route missing')):
                result = (rules or {}).get('route')
            elif 'dns' in post_low or 'resolv' in post_low or 'nameserver' in post_low:
                result = (rules or {}).get('dns')
            elif any(w in post_low for w in ('fail', 'ping fail', 'unreachable', 'timeout', 'gw fail')):
                result = (rules or {}).get('gw')
            else:
                result = (rules or {}).get('gw')
 
    elif key == ('NETWORKING', 'Bond health'):
        # Structured output: 'MII=DOWN' / 'mii=down' — slave interface is down
        if any(w in post_low for w in ('mii=down', 'mii status: down',
                                        'link failure', 'no carrier')):
            result = (rules or {}).get('slave_down')
        elif ch != 'NOCHANGE':
            result = (rules or {}).get('failover')
 
    elif key == ('NETWORKING', 'Team health'):
        if any(w in post_low for w in ('down', 'link failure', 'lost', 'no carrier')):
            result = (rules or {}).get('link_down')
        elif ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('NETWORKING', 'NIC state DOWN'):
        if ch != 'NOCHANGE' and post_out and post_out.strip():
            # Exclude "no interfaces down" / "none down" — that means interfaces recovered
            _is_clear = re.search(r'no\s+\w*\s*(interface|nic|link)s?\s+(in\s+)?down', post_low)
            if not _is_clear and any(w in post_low for w in ('down', 'no carrier', 'link/ether')):
                result = (rules or {}).get('down')
            # else: interface came back up - no remediation action needed
 
    elif key == ('NETWORKING', 'NIC counters (MTU/link state)'):
        if 'mtu' in post_low and ch != 'NOCHANGE':
            result = (rules or {}).get('mtu')
        elif ch != 'NOCHANGE':
            result = (rules or {}).get('state')
 
    elif key == ('NETWORKING', 'CRC Errors on interfaces'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('errors')
 
    # ── NTP ──────────────────────────────────────────────────────────────────
    elif key == ('NTP', 'NTP/Chrony sync status'):
        post_norm_ntp = normalize_output(post_out or '', section, parameter)
        if 'offset_crit' in post_norm_ntp.lower():
            result = (rules or {}).get('offset_crit')
        elif 'offset_warn' in post_norm_ntp.lower():
            result = (rules or {}).get('offset_warn')
        elif 'leap' in post_low:
            result = (rules or {}).get('leap')
        elif ch != 'NOCHANGE':
            result = (rules or {}).get('ref_changed')
 
    elif key == ('NTP', 'Chrony sources'):
        post_norm_ntp = normalize_output(post_out or '', section, parameter)
        if 'unreachable' in post_norm_ntp.lower():
            result = (rules or {}).get('unreachable')
        elif 'degraded' in post_norm_ntp.lower():
            result = (rules or {}).get('degraded')
        elif ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('NTP', 'NTP sync status (ntpq)'):
        post_norm_ntp = normalize_output(post_out or '', section, parameter)
        if 'crit' in post_norm_ntp.lower():
            result = (rules or {}).get('offset_crit')
        elif 'unreachable' in post_norm_ntp.lower():
            result = (rules or {}).get('unreachable')
        elif ch != 'NOCHANGE':
            result = (rules or {}).get('degraded')
 
    # ── HARDWARE ─────────────────────────────────────────────────────────────
    elif key in (('HARDWARE', 'Kernel/hardware errors today'), ('HARDWARE', 'Syslog hardware errors')):
        if ch != 'NOCHANGE' and (post_out or '').strip():
            if 'mce' in post_low or 'machine check' in post_low:
                result = (rules or {}).get('mce')
            elif 'edac' in post_low or 'correctable' in post_low:
                result = (rules or {}).get('edac')
            elif 'i/o error' in post_low or 'blk_update' in post_low:
                result = (rules or {}).get('io_error')
            else:
                result = (rules or {}).get('new_error') or (rules or {}).get('generic')
 
    # ── ISCSI ────────────────────────────────────────────────────────────────
    elif key == ('ISCSI', 'iscsid service status'):
        if any(w in post_low for w in ('stopped', 'failed', 'inactive', 'dead')):
            result = (rules or {}).get('stopped')
 
    elif key == ('ISCSI', 'iSCSI sessions'):
        if ch == 'MISSING_IN_POST' or any(w in post_low for w in ('lost', 'disconnect', 'error')):
            result = (rules or {}).get('lost')
        elif ch == 'NEW_IN_POST':
            result = (rules or {}).get('new')
 
    # ── BACKUP ───────────────────────────────────────────────────────────────
    elif key == ('BACKUP', 'System Backup Status'):
        if any(w in post_low for w in ('fail', 'error', 'missed', 'abort', 'incomplete')):
            result = (rules or {}).get('failed')
        elif ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    # ── SECURITY ─────────────────────────────────────────────────────────────
    elif key == ('SECURITY', 'Auditd state'):
        if any(w in post_low for w in ('stopped', 'inactive', 'failed', 'dead')):
            result = (rules or {}).get('stopped')
        elif ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('SECURITY', 'Audit filesystem headroom'):
        m_pct2 = re.search(r'(\d+)%', post_low)
        if m_pct2 and int(m_pct2.group(1)) >= 80:
            result = (rules or {}).get('high')
 
    elif key == ('SECURITY', 'PATH writable dirs'):
        if ch != 'NOCHANGE' and post_out and post_out.strip():
            result = (rules or {}).get('new_entry')
 
    elif key == ('SECURITY', 'SELinux mode'):
        if 'permissive' in post_low:
            result = (rules or {}).get('permissive')
        elif 'disabled' in post_low:
            result = (rules or {}).get('disabled')
        elif 'enforcing' in post_low and 'permissive' in pre_low:
            result = (rules or {}).get('enforcing')
        elif ch != 'NOCHANGE':
            result = (rules or {}).get('permissive')
 
    elif key == ('SECURITY', 'SELinux AVCs (today)'):
        if ch in ('CHANGED_OUTPUT', 'NEW_IN_POST'):
            result = (rules or {}).get('new_denials')
 
    elif key == ('SECURITY', 'SSHD effective crypto'):
        _weak = frozenset(['rc4', 'des', '3des', 'md5', 'null', 'export', 'arcfour'])
        if any(w in post_low for w in _weak):
            result = (rules or {}).get('weakened')
        elif ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    elif key == ('SECURITY', 'SSHD config crypto lines'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    # ── PROCESSES ────────────────────────────────────────────────────────────
    elif key == ('PROCESSES', 'Zombie processes'):
        if 'defunct' in post_low or ' zs ' in post_low:
            result = (rules or {}).get('new_zombie')
        elif ch not in ('NOCHANGE', 'MISSING_IN_POST'):
            result = (rules or {}).get('new_zombie')
 
    # ── SERVICES ─────────────────────────────────────────────────────────────
    elif key == ('SERVICES', 'Service status (SysV)'):
        if ch != 'NOCHANGE':
            post_norm_svc = normalize_output(post_out or '', section, parameter)
            pre_norm_svc  = normalize_output(pre_out  or '', section, parameter)
            post_l = post_norm_svc.lower()
            pre_l  = pre_norm_svc.lower()
            # Count stopped/running occurrences to detect dominant direction
            post_stopped = post_l.count('stopped') + post_l.count('inactive') + post_l.count('dead')
            pre_stopped  = pre_l.count('stopped')  + pre_l.count('inactive')  + pre_l.count('dead')
            post_running = post_l.count('running') + post_l.count('active')
            pre_running  = pre_l.count('running')  + pre_l.count('active')
            if post_stopped > pre_stopped:
                # More services stopped POST than PRE → service went down
                result = (rules or {}).get('stopped')
            elif post_running > pre_running:
                # More services running POST than PRE → service came up
                result = (rules or {}).get('started')
            else:
                # Mixed or unclear — default to stopped advice as conservative
                result = (rules or {}).get('stopped')
 
    elif key == ('SERVICES', 'Chkconfig list'):
        if ch != 'NOCHANGE':
            result = (rules or {}).get('changed')
 
    # ── PATCHING ─────────────────────────────────────────────────────────────
    elif key == ('PATCHING', 'Available patches (count)'):
        try:
            pre_n  = int(''.join(c for c in (pre_out  or '') if c.isdigit()) or '0')
            post_n = int(''.join(c for c in (post_out or '') if c.isdigit()) or '0')
            if post_n > pre_n:
                result = (rules or {}).get('increased')
            elif post_n < pre_n:
                result = (rules or {}).get('decreased')
        except Exception:
            pass
 
    elif key == ('PATCHING', 'Security patches (count)'):
        try:
            pre_n  = int(''.join(c for c in (pre_out  or '') if c.isdigit()) or '0')
            post_n = int(''.join(c for c in (post_out or '') if c.isdigit()) or '0')
            if post_n > pre_n:
                result = (rules or {}).get('increased')
        except Exception:
            pass
 
    elif key == ('PATCHING', 'Last 20 installed packages'):
        if ch == 'MISSING_IN_POST':
            result = (rules or {}).get('removed')
        elif ch in ('NEW_IN_POST', 'CHANGED_OUTPUT'):
            result = (rules or {}).get('installed')
 
    elif key == ('PATCHING', 'Reboot required'):
        if ch != 'NOCHANGE':
            if any(w in post_low for w in ('reboot', 'restart', 'required', 'yes', 'kernel', 'pending')):
                result = (rules or {}).get('required')
            else:
                result = (rules or {}).get('required')
 
    elif key == ('PATCHING', 'RPM verification'):
        if ch != 'NOCHANGE':
            # Lines without 'c' config flag = binary/library modification
            non_config = [l for l in (post_out or '').splitlines()
                          if l.strip() and ' c ' not in l and not l.strip().startswith('#')]
            if non_config:
                result = (rules or {}).get('binary')
            else:
                result = (rules or {}).get('config')
 
    # ── AGENTS ───────────────────────────────────────────────────────────────
    elif section == 'AGENTS':
        if any(w in post_low for w in ('stopped', 'not-found', 'inactive', 'failed', 'not running', 'dead')):
            result = (rules or {}).get('stopped')
        elif ch != 'NOCHANGE':
            result = (rules or {}).get('stopped')
 
    # ── Append SME/TRM suffix for disruptive actions ──────────────────────────
    if result is not None and key in _DISRUPTIVE_KEYS:
        sev, txt = result
        result = (sev, txt + _SME_SUFFIX)
 
    return result
 
 
def classify_change(a, b):
    """Return the change classification string with intelligent comparison.
    Ignores expected changes like timestamps, uptime, PIDs."""
    
    if a is None:
        return 'NEW_IN_POST'
    if b is None:
        return 'MISSING_IN_POST'
    
    def g(row, k):
        return (row.get(k, '') if row else '') or ''
    
    # Always flag status/score changes as important
    if g(a, 'status') != g(b, 'status'):
        return 'CHANGED_STATUS'
    if g(a, 'severity_score') != g(b, 'severity_score'):
        return 'CHANGED_SCORE'
    
    # Get section and parameter for intelligent comparison
    section = g(a, 'section')
    parameter = g(a, 'parameter')
    
    # Check for command changes
    if g(a, 'command') != g(b, 'command'):
        return 'CHANGED_COMMAND'
    
    # Check if output changed in a meaningful way
    pre_out = g(a, 'output')
    post_out = g(b, 'output')
    
    if pre_out != post_out:
        # Use intelligent comparison
        if outputs_functionally_different(pre_out, post_out, section, parameter):
            return 'CHANGED_OUTPUT'
        else:
            # Output changed but not meaningfully (timestamps, uptime, etc.)
            return 'NOCHANGE'
    
    return 'NOCHANGE'
 
 
def auto_select_pre_post(outdir, host):
    """
    Find the latest POST csv and the most recent PRE csv that precedes it.
    Returns (pre_path, post_path) or exits with an error.
    """
    rx = re.compile(r'^(pre|post)_' + re.escape(host) + r'_(\d{8}_\d{6})\.csv$')
 
    def ts_of(p):
        m = rx.match(os.path.basename(p))
        return m.group(2) if m else None
 
    pre_files  = sorted(
        [p for p in glob.glob(os.path.join(outdir, 'pre_%s_*.csv'  % host)) if ts_of(p)],
        key=ts_of
    )
    post_files = sorted(
        [p for p in glob.glob(os.path.join(outdir, 'post_%s_*.csv' % host)) if ts_of(p)],
        key=ts_of
    )
    if not post_files:
        log_error("No POST reports found in %s/ for host '%s'." % (outdir, host))
        log_error("Run '%s post' first." % sys.argv[0])
        sys.exit(2)
    latest_post = post_files[-1]
    post_ts     = ts_of(latest_post)
    eligible    = [p for p in pre_files if ts_of(p) <= post_ts]
    if not eligible:
        log_error('POST exists but no PRE precedes it.')
        log_error('  POST: %s' % latest_post)
        sys.exit(2)
    return eligible[-1], latest_post
 
 
def do_compare(ts, host, pre_file=None, post_file=None):
    if not pre_file or not post_file:
        log_info('Auto-selecting latest matching pre/post pair...')
        pre_file, post_file = auto_select_pre_post(OUTDIR, host)
 
    for f in (pre_file, post_file):
        if not os.path.isfile(f):
            log_error('File not found: %s' % f)
            sys.exit(2)
 
    cmp_out = os.path.join(OUTDIR, 'compare_%s_%s.csv' % (host, ts))
 
    print()
    log_step('COMPARE')
    print('  %sHost      :%s %s' % (BOLD, RST, host))
    print('  %sPRE  file :%s %s' % (BOLD, RST, pre_file))
    print('  %sPOST file :%s %s' % (BOLD, RST, post_file))
    print('  %sOutput    :%s %s' % (BOLD, RST, cmp_out))
    print()
 
    pre_data  = load_csv_for_compare(pre_file)
    post_data = load_csv_for_compare(post_file)
    all_keys  = sorted(set(pre_data) | set(post_data))
 
    def g(row, k):
        return (row.get(k, '') if row else '') or ''
 
    cmp_rows = []
    stats    = {}
 
    for key in all_keys:
        a  = pre_data.get(key)
        b  = post_data.get(key)
        ch = classify_change(a, b)
        stats[ch] = stats.get(ch, 0) + 1
        section, param = key
        row = {
            'report_time': ts,
            'host':        host,
            'pre_file':    os.path.basename(pre_file),
            'post_file':   os.path.basename(post_file),
            'section':     section,
            'parameter':   param,
            'pre_score':   g(a, 'severity_score'),
            'pre_status':  g(a, 'status'),
            'post_score':  g(b, 'severity_score'),
            'post_status': g(b, 'status'),
            'change':      ch,
            'command':     g(b, 'command') or g(a, 'command'),
            'pre_output':  g(a, 'output'),
            'post_output': g(b, 'output'),
        }
        cmp_rows.append(row)
 
    # Write CSV
    csv_rep = CsvReport(cmp_out, COMPARE_FIELDS)
    for row in cmp_rows:
        csv_rep.add(row)
    csv_rep.flush()
 
    # Print summary
    changed = sum(v for k, v in stats.items() if k != 'NOCHANGE')
    total   = sum(stats.values())
    sep     = '-' * 55
    print(sep)
    print('  COMPARE SUMMARY   Host: %s' % host)
    print(sep)
    print('  Total parameters : %d' % total)
    print('  Unchanged        : %d' % stats.get('NOCHANGE', 0))
    print('  Changed (total)  : %d' % changed)
    for k in ('CHANGED_STATUS', 'CHANGED_SCORE', 'CHANGED_OUTPUT',
              'CHANGED_COMMAND', 'NEW_IN_POST', 'MISSING_IN_POST'):
        if stats.get(k, 0):
            print('    %-25s: %d' % (k, stats[k]))
    print(sep)
    print()
    print('%s%s[OK] Compare complete%s' % (GRN, BOLD, RST))
    print('  %sCSV:%s %s' % (BOLD, RST, cmp_out))
 
    # Generate HTML
    html_path = cmp_out[:-4] + '_report.html'
    build_compare_html(cmp_rows, pre_file, post_file, ts, host, html_path)
    print('  %sHTML:%s %s' % (BOLD, RST, html_path))
    print()
 
 
# ---------------------------------------------------------------------------
# SYSFS READ HELPER
# ---------------------------------------------------------------------------
 
def _read_sysfs(path):
    """Read a sysfs file, return stripped content or empty string."""
    try:
        with open(path, 'r') as fh:
            return fh.read().strip()
    except Exception:
        return ''
 
 
# ---------------------------------------------------------------------------
# HTML REPORT  –  SHARED ASSETS
# ---------------------------------------------------------------------------
 
_SHARED_CSS = """\
@import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;600&family=IBM+Plex+Sans:wght@300;400;500;600&display=swap');
:root{
  --bg:#0d1117;--bg2:#161b22;--bg3:#1c2128;--bd:#30363d;
  --tx:#e6edf3;--dim:#7d8590;--mid:#adbac7;
  --ok:#3fb950;  --ok-bg:#0d2a0f;  --ok-bd:#1a4a1c;
  --wa:#d29922;  --wa-bg:#2d1f00;  --wa-bd:#4a3500;
  --cr:#f85149;  --cr-bg:#2d0a08;  --cr-bd:#5a1210;
  --in:#58a6ff;  --in-bg:#0c1e33;  --in-bd:#1a3a5c;
  --nw:#a371f7;  --nw-bg:#1a1030;  --nw-bd:#3d2060;
  --ms:#ff7b72;  --ms-bg:#2d1010;  --ms-bd:#5a2020;
  --ch:#e3b341;  --ch-bg:#2d2000;  --ch-bd:#5a4000;
  --ac:#f78166;
  --mono:'IBM Plex Mono',monospace;
  --sans:'IBM Plex Sans',sans-serif;
}
*{box-sizing:border-box;margin:0;padding:0;}
body{background:var(--bg);color:var(--tx);font-family:var(--sans);font-size:14px;line-height:1.6;}
.hdr{background:var(--bg2);border-bottom:1px solid var(--bd);padding:20px 32px;
  display:flex;align-items:flex-start;justify-content:space-between;gap:20px;flex-wrap:wrap;}
.hdr h1{font-size:20px;font-weight:600;letter-spacing:-.3px;}
.hdr h1 .hl{color:var(--ac);}
.hm{display:flex;gap:14px;margin-top:8px;flex-wrap:wrap;}
.mi{font-family:var(--mono);font-size:12px;color:var(--dim);}
.mi b{color:var(--mid);}
.mbadge{font-family:var(--mono);font-size:11px;font-weight:600;padding:3px 10px;
  border-radius:4px;letter-spacing:.08em;text-transform:uppercase;white-space:nowrap;}
.mpre {background:var(--in-bg);border:1px solid var(--in-bd);color:var(--in);}
.mpost{background:var(--ok-bg);border:1px solid var(--ok-bd);color:var(--ok);}
.mcmp {background:var(--nw-bg);border:1px solid var(--nw-bd);color:var(--nw);}
.scores{display:grid;gap:1px;background:var(--bd);border-bottom:1px solid var(--bd);}
.sc{background:var(--bg2);padding:14px 20px;display:flex;flex-direction:column;
  gap:3px;cursor:pointer;transition:background .15s;}
.sc:hover{background:var(--bg3);}
.scn{font-family:var(--mono);font-size:28px;font-weight:600;line-height:1;}
.scl{font-size:10px;font-weight:500;letter-spacing:.08em;text-transform:uppercase;color:var(--dim);}
.sc.cr .scn{color:var(--cr);} .sc.wa .scn{color:var(--wa);}
.sc.ok .scn{color:var(--ok);} .sc.in .scn{color:var(--in);}
.sc.nw .scn{color:var(--nw);} .sc.ms .scn{color:var(--ms);}
.sc.ch .scn{color:var(--ch);}
.attn{margin:18px 32px;border:1px solid var(--wa-bd);border-radius:8px;
  background:var(--wa-bg);overflow:hidden;}
.ah{padding:9px 16px;background:rgba(210,153,34,.12);border-bottom:1px solid var(--wa-bd);
  font-size:12px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:var(--wa);}
.al{list-style:none;}
.al li{padding:7px 16px;display:flex;align-items:baseline;flex-wrap:wrap;gap:8px;
  border-bottom:1px solid rgba(48,54,61,.5);font-size:13px;}
.al li:last-child{border-bottom:none;}
.stag{font-family:var(--mono);font-size:11px;color:var(--dim);}
.desc{color:var(--mid);}
.desc code{font-family:var(--mono);font-size:11px;color:var(--tx);}
.fbar{display:flex;gap:8px;padding:12px 32px;border-bottom:1px solid var(--bd);
  background:var(--bg);position:sticky;top:0;z-index:10;flex-wrap:wrap;align-items:center;}
.flbl{font-size:11px;color:var(--dim);font-weight:500;letter-spacing:.05em;text-transform:uppercase;}
.fbtn{background:var(--bg2);border:1px solid var(--bd);color:var(--mid);
  font-family:var(--mono);font-size:11px;padding:4px 12px;border-radius:6px;cursor:pointer;transition:all .15s;}
.fbtn:hover{background:var(--bg3);}
.pill{font-family:var(--mono);font-size:10px;font-weight:600;padding:2px 7px;
  border-radius:4px;letter-spacing:.04em;white-space:nowrap;flex-shrink:0;}
.po{background:var(--ok-bg);border:1px solid var(--ok-bd);color:var(--ok);}
.pw{background:var(--wa-bg);border:1px solid var(--wa-bd);color:var(--wa);}
.pc{background:var(--cr-bg);border:1px solid var(--cr-bd);color:var(--cr);}
.pi{background:var(--in-bg);border:1px solid var(--in-bd);color:var(--in);}
.pn{background:var(--nw-bg);border:1px solid var(--nw-bd);color:var(--nw);}
.pm{background:var(--ms-bg);border:1px solid var(--ms-bd);color:var(--ms);}
.pg{background:var(--ch-bg);border:1px solid var(--ch-bd);color:var(--ch);}
.pq{background:var(--bg3);  border:1px solid var(--bd);   color:var(--dim);}
.main{padding:0 32px 48px;}
.sec{margin-top:24px;}
.sec.sh{display:none;}
.sttl{font-family:var(--mono);font-size:11px;font-weight:600;letter-spacing:.12em;
  text-transform:uppercase;color:var(--dim);padding-bottom:8px;
  border-bottom:1px solid var(--bd);margin-bottom:1px;display:flex;align-items:center;gap:8px;}
.scnt{font-size:10px;color:var(--bg);background:var(--dim);padding:1px 5px;border-radius:10px;}
.row{display:grid;grid-template-columns:210px 68px 1fr;border-bottom:1px solid var(--bd);
  background:var(--bg2);transition:background .1s;}
.row:hover{background:var(--bg3);}
.row.rh{display:none;}
.brc{border-left:3px solid var(--cr);} .brw{border-left:3px solid var(--wa);}
.bro{border-left:3px solid var(--ok);} .bri{border-left:3px solid transparent;}
.rp{padding:10px 14px;font-size:13px;font-weight:500;color:var(--mid);border-right:1px solid var(--bd);}
.rs{padding:10px 12px;border-right:1px solid var(--bd);display:flex;align-items:flex-start;padding-top:12px;}
.rc{padding:9px 16px;}
.out{font-family:var(--mono);font-size:12px;color:var(--mid);white-space:pre-wrap;
  word-break:break-word;max-height:100px;overflow:hidden;position:relative;transition:max-height .3s;}
.out.exp{max-height:3000px;}
.out.clip::after{content:'';position:absolute;bottom:0;left:0;right:0;height:30px;
  background:linear-gradient(transparent,var(--bg2));pointer-events:none;}
.row:hover .out.clip::after{background:linear-gradient(transparent,var(--bg3));}
.xbtn{background:none;border:1px solid var(--bd);color:var(--dim);font-family:var(--mono);
  font-size:10px;padding:2px 8px;border-radius:4px;cursor:pointer;margin-top:4px;
  display:inline-block;transition:all .15s;}
.xbtn:hover{border-color:var(--in);color:var(--in);}
.na{font-family:var(--mono);font-size:12px;color:var(--dim);font-style:italic;}
.crow{display:grid;grid-template-columns:120px 200px 70px 70px 120px 1fr;
  border-bottom:1px solid var(--bd);background:var(--bg2);transition:background .1s;}
.crow:hover{background:var(--bg3);}
.crow.rh{display:none;}
.bcs{border-left:3px solid var(--wa);} .bco{border-left:3px solid var(--in);}
.bcn{border-left:3px solid var(--nw);} .bcm{border-left:3px solid var(--cr);}
.bcq{border-left:3px solid transparent;}
.cc{padding:10px 12px;font-size:12px;border-right:1px solid var(--bd);display:flex;align-items:flex-start;word-wrap:break-word;}
.cc:last-child{border-right:none;}
.ccs{font-family:var(--mono);font-size:11px;color:var(--dim);} .ccp{font-weight:500;color:var(--mid);}
.cst{flex-direction:column;gap:3px;} .carr{font-size:10px;color:var(--dim);font-family:var(--mono);}
.diff{width:100%;display:grid;grid-template-columns:1fr 1fr;gap:6px;}
.dpre,.dpost{font-family:var(--mono);font-size:11px;white-space:pre-wrap;word-break:break-word;
  padding:5px 8px;border-radius:4px;max-height:160px;overflow:hidden;position:relative;}
.dpre{background:#1a1010;border:1px solid var(--cr-bd);color:#ff9a94;}
.dpost{background:#0d1f0d;border:1px solid var(--ok-bd);color:#7ee787;}
.dlbl{font-family:var(--mono);font-size:9px;font-weight:600;letter-spacing:.08em;
  text-transform:uppercase;margin-bottom:3px;display:block;}
.dlp{color:var(--cr);} .dlo{color:var(--ok);}
.dpre.clip::after{content:'';position:absolute;bottom:0;left:0;right:0;height:30px;
  background:linear-gradient(transparent,#1a1010);pointer-events:none;}
.dpost.clip::after{content:'';position:absolute;bottom:0;left:0;right:0;height:30px;
  background:linear-gradient(transparent,#0d1f0d);pointer-events:none;}
.dpre.exp,.dpost.exp{max-height:2000px;}
.sme-warn{display:block;margin-top:9px;padding:8px 13px;background:rgba(255,140,0,.16);border:2px solid #ff8c00;border-radius:6px;color:#ffcc55;font-weight:800;font-size:12.5px;letter-spacing:.025em;line-height:1.55;box-shadow:0 0 8px rgba(255,140,0,.28);}
.advice{margin-top:7px;padding:8px 12px;border-radius:5px;font-size:12px;line-height:1.55;font-family:var(--sans);border-left:3px solid;}.advice-crit{background:#2d0a08;border-color:#f85149;color:#ffa0a0;}.advice-warn{background:#2d1f00;border-color:#d29922;color:#f0c060;}.advice-info{background:#0c1e33;border-color:#58a6ff;color:#90c8ff;}.advice-hdr{font-weight:700;font-size:11px;letter-spacing:.06em;text-transform:uppercase;margin-bottom:3px;}.advice code{font-family:var(--mono);font-size:11px;background:rgba(255,255,255,.08);padding:1px 4px;border-radius:3px;}
mark.removed{background:#7a0e0e;color:#ffe8e6;padding:4px 9px;border-radius:5px;font-weight:900;font-size:14.5px;border:2px solid #ff3333;text-decoration:line-through;letter-spacing:.02em;box-shadow:0 0 8px rgba(255,60,60,.5);display:inline-block;vertical-align:middle;}
mark.added{background:#0a4a18;color:#d0ffe0;padding:4px 9px;border-radius:5px;font-weight:900;font-size:14.5px;border:2px solid #22ee55;letter-spacing:.02em;box-shadow:0 0 8px rgba(34,238,85,.5);display:inline-block;vertical-align:middle;}
mark.chline{display:block;background:rgba(255,200,50,.07);border-left:3px solid #d4a012;padding:1px 5px;margin:1px 0;border-radius:0 3px 3px 0;}
/* Deferred-text emphasis: WARN/CRIT output highlighted so sysadmin sees it instantly (Req 2) */
.out.deferred{font-weight:700;font-size:13px;color:#ffe57a;background:rgba(255,200,0,.08);
  border:1px solid rgba(255,180,0,.28);border-radius:4px;padding:4px 8px;
  box-shadow:0 0 6px rgba(255,180,0,.18);}
.out.deferred.clip{max-height:160px;}
.nc{font-family:var(--mono);font-size:11px;color:var(--dim);font-style:italic;}
.chdr{background:var(--bg3);border-left:3px solid transparent;}
.chdr .cc{font-family:var(--mono);font-size:10px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:var(--dim);}
.scores-cmp{display:grid;grid-template-columns:repeat(6,1fr);gap:1px;background:var(--bd);border-bottom:1px solid var(--bd);}
.foot{border-top:1px solid var(--bd);padding:14px 32px;font-family:var(--mono);font-size:11px;
  color:var(--dim);display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;}
"""
 
_SHARED_JS = """\
function xp(id,btn){
  var el=document.getElementById(id);
  var isExp=el.className.indexOf('exp')>=0;
  if(isExp){el.className=el.className.replace(/\\bexp\\b/,'clip');btn.innerHTML='&#9660; expand';}
  else{el.className=el.className.replace(/\\bclip\\b/,'exp');btn.innerHTML='&#9650; collapse';}
}
function clrB(){var bs=document.querySelectorAll('.fbtn');for(var i=0;i<bs.length;i++){bs[i].className='fbtn';}}
function ppF(s,id,c){
  clrB();var b=document.getElementById(id);if(b){b.className='fbtn '+c;}
  var rs=document.querySelectorAll('.row');
  for(var i=0;i<rs.length;i++){
    var r=rs[i];var st=r.getAttribute('data-s')||'INFO';
    var v=(s==='ALL'||st===s);
    if(v){r.className=r.className.replace(/\\brh\\b/,'').trim();}
    else if(r.className.indexOf('rh')<0){r.className+=' rh';}
  }
  var ss=document.querySelectorAll('.sec');
  for(var j=0;j<ss.length;j++){
    var v2=ss[j].querySelectorAll('.row:not(.rh)').length>0;
    if(v2){ss[j].className=ss[j].className.replace(/\\bsh\\b/,'').trim();}
    else if(ss[j].className.indexOf('sh')<0){ss[j].className+=' sh';}
  }
}
function cmpF(ch,id,c){
  clrB();var b=document.getElementById(id);if(b){b.className='fbtn '+c;}
  var rs=document.querySelectorAll('.crow:not(.chdr)');
  for(var i=0;i<rs.length;i++){
    var r=rs[i];var chv=r.getAttribute('data-ch')||'NOCHANGE';var m;
    if(ch==='ALL'){m=true;}
    else if(ch==='CHANGED'){m=(chv==='CHANGED_STATUS'||chv==='CHANGED_SCORE'||chv==='CHANGED_OUTPUT'||chv==='CHANGED_COMMAND'||chv==='NEW_IN_POST'||chv==='MISSING_IN_POST');}
    else if(ch==='CHANGED_OUTPUT'){m=(chv==='CHANGED_OUTPUT'||chv==='CHANGED_COMMAND');}
    else{m=(chv===ch);}
    if(m){r.className=r.className.replace(/\\brh\\b/,'').trim();}
    else if(r.className.indexOf('rh')<0){r.className+=' rh';}
  }
}
/* On page load: show only changed rows — NOCHANGE hidden by default (Req 2 & 3) */
window.addEventListener('DOMContentLoaded',function(){cmpF('CHANGED','fg','pg');});
"""
 
# Unique ID counter for expand/collapse buttons
_UID = [0]
 
 
def _uid():
    _UID[0] += 1
    return 'e%d' % _UID[0]
 
 
_STATUS_PILL = {
    'OK':   u'<span class="pill po">OK</span>',
    'WARN': u'<span class="pill pw">WARN</span>',
    'CRIT': u'<span class="pill pc">CRIT</span>',
    'INFO': u'<span class="pill pi">INFO</span>',
}
 
_CHANGE_PILL = {
    'NOCHANGE':        u'<span class="pill pq">NO CHANGE</span>',
    'CHANGED_STATUS':  u'<span class="pill pg">STATUS</span>',
    'CHANGED_SCORE':   u'<span class="pill pg">SCORE</span>',
    'CHANGED_OUTPUT':  u'<span class="pill pg">OUTPUT</span>',
    'CHANGED_COMMAND': u'<span class="pill pg">COMMAND</span>',
    'NEW_IN_POST':     u'<span class="pill pn">NEW</span>',
    'MISSING_IN_POST': u'<span class="pill pm">MISSING</span>',
}
 
_STATUS_BDR = {'CRIT': 'brc', 'WARN': 'brw', 'OK': 'bro', 'INFO': 'bri'}
_CHANGE_BDR = {
    'CHANGED_STATUS': 'bcs', 'CHANGED_SCORE':  'bcs',
    'CHANGED_OUTPUT': 'bco', 'CHANGED_COMMAND': 'bco',
    'NEW_IN_POST':    'bcn', 'MISSING_IN_POST': 'bcm',
    'NOCHANGE':       'bcq',
}
 
 
def _spill(s):
    return _STATUS_PILL.get(s, u'<span class="pill pi">%s</span>' % html_esc(s))
 
 
def _cpill(c):
    return _CHANGE_PILL.get(c, u'<span class="pill pg">%s</span>' % html_esc(c.replace('_', ' ')))
 
 
def _render_out(text, status=''):
    """Output cell with expand/collapse for long content.
    WARN/CRIT outputs rendered with highlighted/bold/larger deferred styling
    so they immediately catch the sysadmin's eye (Requirement 2)."""
    text = (text or '').strip()
    if not text or text.lower().startswith('n/a'):
        display = text if text else u'\u2014'
        return u'<span class="na">%s</span>' % html_esc(display)
    lines   = text.split('\n')
    escaped = html_esc(text)
    # Apply deferred-text emphasis class for WARN / CRIT rows
    is_deferred = status in ('WARN', 'CRIT')
    out_cls = 'out deferred' if is_deferred else 'out'
    if len(lines) <= 3 and len(text) < 180:
        return u'<span class="%s">%s</span>' % (out_cls, escaped)
    eid = _uid()
    return uformat(
        u'<div class="{cls} clip" id="{id}">{c}</div>'
        u'<button class="xbtn" onclick="xp(\'{id}\',this)">&#9660; expand</button>',
        cls=out_cls, id=eid, c=escaped
    )
 
 
def _wrap_html(title, body):
    html = uformat(
        u'<!DOCTYPE html>\n<html lang="en">\n<head>\n'
        u'<meta charset="UTF-8">\n'
        u'<meta name="viewport" content="width=device-width,initial-scale=1.0">\n'
        u'<title>{t}</title>\n'
        u'<style>{css}</style>\n'
        u'</head>\n<body>\n{body}\n'
        u'<script>{js}</script>\n'
        u'</body>\n</html>',
        t=html_esc(title), css=_SHARED_CSS, body=body, js=_SHARED_JS
    )
    
    # On Python 2, io.open with encoding expects unicode, not str
    if PY2:
        if isinstance(html, str):
            html = html.decode('utf-8', 'replace')
    
    return html
 
 
def _ts_fmt(ts):
    m = re.match(r'(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})', ts or '')
    if m:
        g = m.groups()
        return '%s-%s-%s %s:%s:%s' % (g[0], g[1], g[2], g[3], g[4], g[5])
    return ts or ''
 
 
# ---------------------------------------------------------------------------
# HTML BUILDER – PRE / POST
# ---------------------------------------------------------------------------
 
def build_prepost_html(rows, mode, src_csv, html_path):
    if not rows:
        return
 
    host   = rows[0].get('host', '')
    ts     = rows[0].get('report_time', '')
    ts_d   = _ts_fmt(ts)
    mlabel = mode.upper()
    badge  = 'mpre' if mode == 'pre' else 'mpost'
 
    sysmeta = {}
    for r in rows:
        if r.get('section') == 'SYSTEM':
            sysmeta[r.get('parameter', '')] = r.get('output', '')
 
    sc     = count_by(r.get('status', 'INFO') for r in rows)
    n_crit = sc.get('CRIT', 0)
    n_warn = sc.get('WARN', 0)
    n_ok   = sc.get('OK',   0)
    n_all  = len(rows)
 
    scores = uformat(
        u'<div class="scores" style="grid-template-columns:repeat(4,1fr)">'
        u'<div class="sc cr" onclick="ppF(\'CRIT\',\'fc\',\'pc\')">'
        u'<span class="scn">{cr}</span><span class="scl">Critical</span></div>'
        u'<div class="sc wa" onclick="ppF(\'WARN\',\'fw\',\'pw\')">'
        u'<span class="scn">{wa}</span><span class="scl">Warnings</span></div>'
        u'<div class="sc ok" onclick="ppF(\'OK\',\'fo\',\'po\')">'
        u'<span class="scn">{ok}</span><span class="scl">OK</span></div>'
        u'<div class="sc in" onclick="ppF(\'ALL\',\'fa\',\'pi\')">'
        u'<span class="scn">{al}</span><span class="scl">Total Checks</span></div>'
        u'</div>',
        cr=n_crit, wa=n_warn, ok=n_ok, al=n_all
    )
 
    attn_rows = [r for r in rows if r.get('status') in ('WARN', 'CRIT')]
    attn = ''
    if attn_rows:
        items = ''
        for r in attn_rows:
            out_t = (r.get('output') or '').strip()
            snip  = ''
            if out_t and not out_t.lower().startswith('n/a'):
                preview = out_t[:100] + ('...' if len(out_t) > 100 else '')
                snip = u' &mdash; <code>%s</code>' % html_esc(preview)
            items += uformat(
                u'<li>{pill}<span class="stag">{sec}</span>'
                u'<span class="desc">{param}{snip}</span></li>',
                pill=_spill(r.get('status', 'WARN')),
                sec=html_esc(r.get('section', '')),
                param=html_esc(r.get('parameter', '')),
                snip=snip
            )
        attn = uformat(
            u'<div class="attn"><div class="ah">&#9888; {n} item{s} need review</div>'
            u'<ul class="al">{items}</ul></div>',
            n=len(attn_rows), s=u's' if len(attn_rows) != 1 else u'', items=items
        )
 
    fbar = (
        u'<div class="fbar"><span class="flbl">Filter:</span>'
        u'<button class="fbtn pi" id="fa" onclick="ppF(\'ALL\',\'fa\',\'pi\')">All</button>'
        u'<button class="fbtn" id="fw" onclick="ppF(\'WARN\',\'fw\',\'pw\')">&#9888; Warnings</button>'
        u'<button class="fbtn" id="fc" onclick="ppF(\'CRIT\',\'fc\',\'pc\')">&#10005; Critical</button>'
        u'<button class="fbtn" id="fo" onclick="ppF(\'OK\',\'fo\',\'po\')">&#10003; OK</button>'
        u'</div>'
    )
 
    sec_order = []
    by_sec    = {}
    for r in rows:
        s = r.get('section', 'OTHER')
        if s not in by_sec:
            sec_order.append(s)
            by_sec[s] = []
        by_sec[s].append(r)
 
    secs_html = ''
    for s in sec_order:
        rlist = by_sec[s]
        rhtml = ''
        for r in rlist:
            st  = r.get('status', 'INFO')
            bdr = _STATUS_BDR.get(st, 'bri')
            rhtml += uformat(
                u'<div class="row {bdr}" data-s="{st}">'
                u'<div class="rp">{param}</div>'
                u'<div class="rs">{pill}</div>'
                u'<div class="rc">{out}</div>'
                u'</div>',
                bdr=bdr, st=html_esc(st),
                param=html_esc(r.get('parameter', '')),
                pill=_spill(st),
                out=_render_out(r.get('output', ''), r.get('status', ''))
            )
        secs_html += uformat(
            u'<div class="sec"><div class="sttl">{sec}'
            u'<span class="scnt">{n}</span></div>{rows}</div>',
            sec=html_esc(s.title()), n=len(rlist), rows=rhtml
        )
 
    body = uformat(
        u'<div class="hdr"><div>'
        u'<h1>{ml} Check &mdash; <span class="hl">{host}</span></h1>'
        u'<div class="hm">'
        u'<div class="mi"><b>FQDN</b>&nbsp;{fqdn}</div>'
        u'<div class="mi"><b>Time</b>&nbsp;{ts}</div>'
        u'<div class="mi"><b>OS</b>&nbsp;{os}</div>'
        u'<div class="mi"><b>Kernel</b>&nbsp;{kern}</div>'
        u'<div class="mi"><b>Uptime</b>&nbsp;{up}</div>'
        u'<div class="mi"><b>Platform</b>&nbsp;{virt}</div>'
        u'</div></div>'
        u'<span class="mbadge {badge}">{ml}</span></div>'
        u'{scores}{attn}{fbar}'
        u'<div class="main">{secs}</div>'
        u'<div class="foot">'
        u'<span>CSV: {src}</span>'
        u'<span>Python {pyv} &bull; rhel_pre_post_compare_checks v{ver}</span>'
        u'</div>',
        ml=html_esc(mlabel), host=html_esc(host),
        fqdn=html_esc(sysmeta.get('Hostname', host)),
        ts=html_esc(ts_d),
        os=html_esc(sysmeta.get('OS Release', '')),
        kern=html_esc(sysmeta.get('Kernel', '')),
        up=html_esc(sysmeta.get('Uptime', '').strip()),
        virt=html_esc(sysmeta.get('Virtualization', '')),
        badge=badge,
        scores=scores, attn=attn, fbar=fbar, secs=secs_html,
        src=html_esc(os.path.basename(src_csv)),
        pyv=html_esc(PY_STR), ver=html_esc(VERSION)
    )
 
    doc = _wrap_html('%s Check - %s - %s' % (mlabel, host, ts_d), body)
    with open_utf8_w(html_path) as fh:
        fh.write(doc)
    
    # Set file permissions to 755
    set_permissions(html_path)
 
 
# ---------------------------------------------------------------------------
# HTML BUILDER – COMPARE
# ---------------------------------------------------------------------------
 
def _word_diff(pre_text, post_text):
    """Generate word-level diff highlighting only changed words.
    Returns (pre_html, post_html) with <mark> tags around changed words."""
    
    # Split into words while preserving whitespace
    import re
    
    # Tokenize into words and whitespace
    pre_tokens = re.findall(r'\S+|\s+', pre_text)
    post_tokens = re.findall(r'\S+|\s+', post_text)
    
    # Simple word-by-word comparison
    # This is not a true LCS diff but works well for our use case
    pre_result = []
    post_result = []
    
    # Find common prefix
    common_start = 0
    for i in range(min(len(pre_tokens), len(post_tokens))):
        if pre_tokens[i] == post_tokens[i]:
            common_start = i + 1
        else:
            break
    
    # Find common suffix
    common_end = 0
    for i in range(1, min(len(pre_tokens) - common_start, len(post_tokens) - common_start) + 1):
        if pre_tokens[-i] == post_tokens[-i]:
            common_end = i
        else:
            break
    
    # Build result with highlighting
    # PRE: common + <mark>removed</mark> + common
    for i, token in enumerate(pre_tokens):
        if i < common_start or i >= len(pre_tokens) - common_end:
            # Common part - no highlight
            pre_result.append(html_esc(token))
        else:
            # Changed/removed part - highlight in red
            if token.strip():  # Don't highlight pure whitespace
                pre_result.append(u'<mark class="removed">%s</mark>' % html_esc(token))
            else:
                pre_result.append(html_esc(token))
    
    # POST: common + <mark>added</mark> + common
    for i, token in enumerate(post_tokens):
        if i < common_start or i >= len(post_tokens) - common_end:
            # Common part - no highlight
            post_result.append(html_esc(token))
        else:
            # Changed/added part - highlight in green
            if token.strip():  # Don't highlight pure whitespace
                post_result.append(u'<mark class="added">%s</mark>' % html_esc(token))
            else:
                post_result.append(html_esc(token))
    
    return u''.join(pre_result), u''.join(post_result)
 
 
 
def _smart_line_diff(pre_text, post_text, section, parameter):
    """
    Unified smart line-differ used for ALL sections.
 
    Strategy:
    - Normalise both sides (strips time/PID noise).
    - Use difflib SequenceMatcher on the normalised lines to detect
      equal / replaced / inserted / deleted hunks.
    - For EQUAL hunks: suppress (don't show unchanged lines) UNLESS
      the caller wants context — keeps the diff compact.
    - For changed hunks: show original (un-normalised) lines with
      word-level highlights so the sysadmin sees the real text.
    - Returns (pre_html, post_html) ready for insertion into the diff widget.
    - Never truncates mid-line.
    """
    import difflib
 
    pre_norm  = normalize_output(pre_text,  section, parameter)
    post_norm = normalize_output(post_text, section, parameter)
 
    pre_raw_lines  = pre_text.split(u'\n')
    post_raw_lines = post_text.split(u'\n')
    pre_norm_lines  = pre_norm.split(u'\n')
    post_norm_lines = post_norm.split(u'\n')
 
    # Pad so indices align
    def pad(lst, n): return lst + [u''] * (n - len(lst))
    n = max(len(pre_norm_lines), len(post_norm_lines))
    pre_norm_lines  = pad(pre_norm_lines,  n)
    post_norm_lines = pad(post_norm_lines, n)
    pre_raw_lines   = pad(pre_raw_lines,   n)
    post_raw_lines  = pad(post_raw_lines,  n)
 
    # autojunk= was added in Python 2.7 — omit for RHEL 6 (Python 2.6) compatibility.
    # For our short diff sequences (typically <200 lines) autojunk makes no difference.
    sm = difflib.SequenceMatcher(None, pre_norm_lines, post_norm_lines)
 
    pre_html_parts  = []
    post_html_parts = []
    has_diff = False
 
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == 'equal':
            continue   # suppress unchanged lines — sysadmin only needs to see changes
 
        has_diff = True
 
        if tag == 'replace':
            # Pair up lines and word-diff each pair.
            # Use NORMALIZED lines for the word-diff so that noise columns
            # stripped by normalize_output (e.g. Chrony LastRx, PID fields)
            # are not highlighted as changes — only the meaningful differences
            # (e.g. offset/reach values) appear marked.
            pre_block_n  = pre_norm_lines[i1:i2]
            post_block_n = post_norm_lines[j1:j2]
            maxlen = max(len(pre_block_n), len(post_block_n))
            pre_block_n  = pad(pre_block_n,  maxlen)
            post_block_n = pad(post_block_n, maxlen)
            for pl, ql in zip(pre_block_n, post_block_n):
                if pl.strip() == '' and ql.strip() == '':
                    continue
                ph_l, oh_l = _word_diff(pl, ql)
                pre_html_parts.append(ph_l)
                post_html_parts.append(oh_l)
 
        elif tag == 'delete':
            # Use normalized lines so stripped columns (e.g. Chrony LastRx) don't appear
            for pl in pre_norm_lines[i1:i2]:
                if pl.strip():
                    pre_html_parts.append(
                        u'<mark class="removed">%s</mark>' % html_esc(pl))
                    post_html_parts.append(u'<span style="opacity:.35">&#x2205;</span>')
 
        elif tag == 'insert':
            for ql in post_norm_lines[j1:j2]:
                if ql.strip():
                    pre_html_parts.append(u'<span style="opacity:.35">&#x2205;</span>')
                    post_html_parts.append(
                        u'<mark class="added">%s</mark>' % html_esc(ql))
 
    if not has_diff:
        msg = u'<em style="color:var(--dim);font-size:11px">no meaningful change after normalisation</em>'
        return msg, msg
 
    return u'\n'.join(pre_html_parts), u'\n'.join(post_html_parts)
 
 
def _needs_clip(html_content, raw_text=''):
    """Return True when content should be clipped with an expand button.
    Threshold: more than 4 visible lines OR more than 300 characters of raw text.
    The dpre/dpost panes have max-height:110px (~5-6 lines visible),
    so anything beyond 4 lines needs an expand button for full visibility."""
    line_count = html_content.count(u'\n') + 1
    char_count  = len(raw_text) if raw_text else len(html_content)
    return line_count > 4 or char_count > 300
 
 
def _render_diff(ch, pre_out, post_out, section='', parameter='', pre_status='', post_status=''):
    """Render diff with smart line-level + word-level highlighting.
    Only changed lines are shown. Unchanged lines are suppressed (Req 3).
    Changed tokens are highlighted bold+larger for instant sysadmin recognition.
    Expand/collapse button added whenever content exceeds 4 lines or 300 chars (Fix 8)."""
 
    if ch == 'NOCHANGE':
        return u'<span class="nc">&mdash; no change &mdash;</span>'
 
    absent   = u'<em style="color:var(--dim)">not present</em>'
    eid_pre  = _uid()
    eid_post = _uid()
 
    # Status-change annotation (shown above the diff pane)
    status_ann = u''
    if ch in ('CHANGED_STATUS', 'CHANGED_SCORE') and pre_status and post_status and pre_status != post_status:
        status_ann = uformat(
            u'<div style="margin-bottom:5px;font-size:11px;font-weight:700;">'
            u'Status: {ps} &rarr; {qs}</div>',
            ps=_spill(pre_status), qs=_spill(post_status)
        )
 
    if ch == 'NEW_IN_POST':
        ph     = absent
        oh_raw = (post_out or '').strip()
        oh     = html_esc(oh_raw)
        pcls   = ''
        ocls   = 'clip' if _needs_clip(oh, oh_raw) else ''
 
    elif ch == 'MISSING_IN_POST':
        ph_raw = (pre_out or '').strip()
        ph     = html_esc(ph_raw)
        oh     = absent
        pcls   = 'clip' if _needs_clip(ph, ph_raw) else ''
        ocls   = ''
 
    else:
        pre_text  = (pre_out  or '').strip()
        post_text = (post_out or '').strip()
 
        ph, oh = _smart_line_diff(pre_text, post_text, section, parameter)
 
        # Add clip/expand whenever content exceeds visible area (> 4 lines or > 300 chars)
        pcls = 'clip' if _needs_clip(ph, pre_text)  else ''
        ocls = 'clip' if _needs_clip(oh, post_text) else ''
 
    pxb = (u'<button class="xbtn" onclick="xp(\'%s\',this)">&#9660; expand</button>' % eid_pre  if pcls else u'')
    oxb = (u'<button class="xbtn" onclick="xp(\'%s\',this)">&#9660; expand</button>' % eid_post if ocls else u'')
 
    return uformat(
        u'{ann}<div class="diff">'
        u'<div><span class="dlbl dlp">PRE</span>'
        u'<div class="dpre {pcls}" id="{ep}">{ph}</div>{pxb}</div>'
        u'<div><span class="dlbl dlo">POST</span>'
        u'<div class="dpost {ocls}" id="{eo}">{oh}</div>{oxb}</div>'
        u'</div>',
        ann=status_ann,
        pcls=pcls, ep=eid_pre, ph=ph, pxb=pxb,
        ocls=ocls, eo=eid_post, oh=oh, oxb=oxb
    )
 
def build_compare_html(cmp_rows, pre_file, post_file, ts, host, html_path):
    ts_d = _ts_fmt(ts)
    cc   = count_by(r.get('change', 'NOCHANGE') for r in cmp_rows)
    tot  = len(cmp_rows)
    n_nc  = cc.get('NOCHANGE', 0)
    n_mis = cc.get('MISSING_IN_POST', 0)
    n_new = cc.get('NEW_IN_POST', 0)
    n_st  = cc.get('CHANGED_STATUS', 0) + cc.get('CHANGED_SCORE', 0)
    n_out = cc.get('CHANGED_OUTPUT', 0) + cc.get('CHANGED_COMMAND', 0)
    n_chg = tot - n_nc
 
    n_chg_all = n_mis + n_new + n_st + n_out
 
    scores = uformat(
        u'<div class="scores-cmp">'
        u'<div class="sc ch" onclick="cmpF(\'CHANGED\',\'fg\',\'pg\')">'
        u'<span class="scn">{chg}</span><span class="scl">&#916; All Changes</span></div>'
        u'<div class="sc wa" onclick="cmpF(\'CHANGED_STATUS\',\'fs\',\'pw\')">'
        u'<span class="scn">{st}</span><span class="scl">Status Changed</span></div>'
        u'<div class="sc ch" onclick="cmpF(\'CHANGED_OUTPUT\',\'fo\',\'pg\')">'
        u'<span class="scn">{out}</span><span class="scl">Output Changed</span></div>'
        u'<div class="sc nw" onclick="cmpF(\'NEW_IN_POST\',\'fn\',\'pn\')">'
        u'<span class="scn">{nw}</span><span class="scl">New in POST</span></div>'
        u'<div class="sc ms" onclick="cmpF(\'MISSING_IN_POST\',\'fm\',\'pm\')">'
        u'<span class="scn">{mis}</span><span class="scl">Missing in POST</span></div>'
        u'<div class="sc ok" onclick="cmpF(\'NOCHANGE\',\'fq\',\'po\')">'
        u'<span class="scn">{nc}</span><span class="scl">Unchanged</span></div>'
        u'</div>',
        chg=n_chg_all, mis=n_mis, st=n_st, out=n_out, nw=n_new, nc=n_nc
    )
 
    notable = [r for r in cmp_rows if r.get('change', 'NOCHANGE') != 'NOCHANGE']
    # Build advice for all notable rows upfront for summary
    notable_with_advice = []
    for r in notable:
        adv = get_action_advice(r.get('section',''), r.get('parameter',''),
                               r.get('change',''), r.get('pre_output',''), r.get('post_output',''))
        notable_with_advice.append((r, adv))
    # Sort: CRITICAL first, then WARNING, then others
    def _adv_sort(ra):
        r, a = ra
        if a and a[0] == 'CRITICAL': return 0
        if a and a[0] == 'WARNING':  return 1
        return 2
    notable_with_advice.sort(key=_adv_sort)
    n_crit = sum(1 for _,a in notable_with_advice if a and a[0]=='CRITICAL')
    n_warn = sum(1 for _,a in notable_with_advice if a and a[0]=='WARNING')
    attn = ''
    if notable_with_advice:
        items = u''
        for r, adv in notable_with_advice[:25]:
            adv_tag = u''
            if adv:
                _ac = {'CRITICAL':'pc','WARNING':'pw'}.get(adv[0],'pi')
                adv_tag = u'<span class="pill %s" style="font-size:9px;">%s</span>' % (_ac, html_esc(adv[0]))
            items += uformat(
                u'<li>{at}{cp}<span class="stag">{sec}</span>'
                u'<span class="desc">{param}</span></li>',
                at=adv_tag,
                cp=_cpill(r.get('change', '')),
                sec=html_esc(r.get('section', '')),
                param=html_esc(r.get('parameter', ''))
            )
        if len(notable_with_advice) > 25:
            items += u'<li style="color:var(--dim);font-size:12px;padding:6px 16px">&hellip; and %d more</li>' % (len(notable_with_advice) - 25)
        sev_summary = u''
        if n_crit: sev_summary += u' &nbsp;<span class="pill pc">%d CRITICAL</span>' % n_crit
        if n_warn: sev_summary += u' &nbsp;<span class="pill pw">%d WARNING</span>'  % n_warn
        attn = uformat(
            u'<div class="attn"><div class="ah">&#916; {n} parameter{s} changed{sev}</div>'
            u'<ul class="al">{items}</ul></div>',
            n=len(notable_with_advice),
            s=u's' if len(notable_with_advice) != 1 else u'',
            sev=sev_summary, items=items
        )
 
    fbar = (
        u'<div class="fbar"><span class="flbl">Show:</span>'
        u'<button class="fbtn pg" id="fg" onclick="cmpF(\'CHANGED\',\'fg\',\'pg\')">&#916; All Changes</button>'
        u'<button class="fbtn" id="fs" onclick="cmpF(\'CHANGED_STATUS\',\'fs\',\'pw\')">Status Changed</button>'
        u'<button class="fbtn" id="fo" onclick="cmpF(\'CHANGED_OUTPUT\',\'fo\',\'pg\')">Output Changed</button>'
        u'<button class="fbtn" id="fn" onclick="cmpF(\'NEW_IN_POST\',\'fn\',\'pn\')">New in POST</button>'
        u'<button class="fbtn" id="fm" onclick="cmpF(\'MISSING_IN_POST\',\'fm\',\'pm\')">Missing in POST</button>'
        u'<button class="fbtn" id="fq" onclick="cmpF(\'NOCHANGE\',\'fq\',\'po\')">Unchanged</button>'
        u'<button class="fbtn" id="fa" onclick="cmpF(\'ALL\',\'fa\',\'pi\')">All</button>'
        u'</div>'
    )
 
    col_hdr = (
        u'<div class="crow chdr">'
        u'<div class="cc">Section</div><div class="cc">Parameter</div>'
        u'<div class="cc">PRE</div><div class="cc">POST</div>'
        u'<div class="cc">Change</div>'
        u'<div class="cc">Output diff (PRE &rarr; POST)</div>'
        u'</div>'
    )
 
    rows_html = u''
    for r in cmp_rows:
        ch     = r.get('change', 'NOCHANGE')
        pre_s  = r.get('pre_status',  '')
        post_s = r.get('post_status', '')
        bdr    = _CHANGE_BDR.get(ch, 'bcq')
        if pre_s == post_s:
            stp   = _spill(pre_s) if pre_s else u'<span class="na">&mdash;</span>'
            stpo  = u''
            arrow = u''
        else:
            stp   = _spill(pre_s)  if pre_s  else u'<span class="na">&mdash;</span>'
            stpo  = _spill(post_s) if post_s else u'<span class="na">&mdash;</span>'
            arrow = u'<span class="carr">&#8595;</span>'
        # Generate action advice — only for rows that actually changed.
        # Belt-and-suspenders: NOCHANGE rows must NEVER receive advice or SME warnings.
        if ch != 'NOCHANGE':
            _adv = get_action_advice(
                r.get('section',''), r.get('parameter',''), ch,
                r.get('pre_output',''), r.get('post_output','')
            )
        else:
            _adv = None
        if _adv:
            _adv_sev, _adv_txt = _adv
            _adv_cls = {'CRITICAL':'advice-crit','WARNING':'advice-warn'}.get(_adv_sev,'advice-info')
            # Format inline code snippets
            _adv_formatted = re.sub(r'`([^`]+)`', r'<code>\1</code>', html_esc(_adv_txt))
            # Also format bareword commands in single quotes
            _adv_formatted = _adv_formatted.replace("''", '&apos;')
            # Convert newlines to <br> so multi-line advice renders correctly
            _adv_formatted = _adv_formatted.replace(u'\n', u'<br>')
            # Style the SME/TRM escalation warning as a visually distinct call-out block
            _sme_html_marker = html_esc(u'\u26a0\ufe0f  DISRUPTIVE ACTION')
            if _sme_html_marker in _adv_formatted:
                # Split at the SME marker and wrap it in a bold orange box
                _parts = _adv_formatted.split(_sme_html_marker, 1)
                _adv_formatted = (
                    _parts[0].rstrip(u'<br>') +
                    u'<div class="sme-warn">&#9888;&nbsp;&nbsp;DISRUPTIVE ACTION &mdash; '
                    u'Consult your SME (Subject Matter Expert) or TRM (Technical Recovery Manager) '
                    u'BEFORE executing. Do NOT proceed without change-window approval '
                    u'and a validated rollback plan.</div>'
                )
            _advice_html = uformat(
                u'<div class="advice {cls}">'
                u'<div class="advice-hdr">&#9656; Action &mdash; {sev}</div>'
                u'{txt}'
                u'</div>',
                cls=_adv_cls, sev=html_esc(_adv_sev), txt=_adv_formatted
            )
        else:
            _advice_html = u''
        _diff_html = _render_diff(ch, r.get('pre_output', ''), r.get('post_output', ''),
                            r.get('section', ''), r.get('parameter', ''),
                            r.get('pre_status', ''), r.get('post_status', ''))
        rows_html += uformat(
            u'<div class="crow {bdr}" data-ch="{ch}">'
            u'<div class="cc ccs">{sec}</div>'
            u'<div class="cc ccp">{param}</div>'
            u'<div class="cc cst">{stp}{arr}</div>'
            u'<div class="cc cst">{stpo}</div>'
            u'<div class="cc">{cp}</div>'
            u'<div class="cc" style="display:block;padding:7px 11px;">{diff}{adv}</div>'
            u'</div>',
            bdr=bdr, ch=html_esc(ch),
            sec=html_esc(r.get('section', '')),
            param=html_esc(r.get('parameter', '')),
            stp=stp, arr=arrow, stpo=stpo,
            cp=_cpill(ch),
            diff=_diff_html,
            adv=_advice_html
        )
 
    # ── Extract system metadata from compare rows (SYSTEM section) ─────────
    pre_sysmeta  = {}
    post_sysmeta = {}
    for r in cmp_rows:
        if r.get('section') == 'SYSTEM':
            param = r.get('parameter', '')
            pre_sysmeta[param]  = (r.get('pre_output',  '') or '').strip()
            post_sysmeta[param] = (r.get('post_output', '') or '').strip()
 
    def _fmeta(d, key):
        """Return first non-blank, non-N/A line from a sysmeta value."""
        for line in (d.get(key, '') or '').split('\n'):
            line = line.strip()
            if line and not line.lower().startswith('n/a'):
                return line
        return ''
 
    def _ts_from_fname(fname):
        mo = re.search(r'(\d{8})_(\d{6})', os.path.basename(fname))
        if mo:
            d, t = mo.group(1), mo.group(2)
            return u'%s-%s-%s %s:%s:%s' % (d[:4], d[4:6], d[6:], t[:2], t[2:4], t[4:])
        return u''
 
    pre_run_ts  = _ts_from_fname(pre_file)
    post_run_ts = _ts_from_fname(post_file)
    fqdn_val    = _fmeta(pre_sysmeta, 'Hostname') or host
    os_val      = _fmeta(pre_sysmeta, 'OS Release')
    kern_pre    = _fmeta(pre_sysmeta, 'Kernel')
    kern_post   = _fmeta(post_sysmeta, 'Kernel')
    uptime_v    = _fmeta(pre_sysmeta, 'Uptime')
    virt_v      = _fmeta(pre_sysmeta, 'Virtualization')
 
    # Show kernel as "pre → post (CHANGED)" when it changed
    if kern_pre and kern_post and kern_pre != kern_post:
        kern_disp = (u'%s &nbsp;&#8594;&nbsp; <span style="color:var(--wa)">%s</span>'
                     % (html_esc(kern_pre), html_esc(kern_post)))
    else:
        kern_disp = html_esc(kern_pre or kern_post)
 
    def _mi(label, value):
        if not value:
            return u''
        return u'<div class="mi"><b>%s</b>&nbsp;%s</div>' % (label, value)
 
    meta_rows = (
        _mi(u'Host',      html_esc(fqdn_val)) +
        _mi(u'PRE run',   html_esc(pre_run_ts)) +
        _mi(u'POST run',  html_esc(post_run_ts)) +
        _mi(u'OS',        html_esc(os_val)) +
        ((u'<div class="mi"><b>Kernel</b>&nbsp;%s</div>' % kern_disp)
         if (kern_pre or kern_post) else u'') +
        _mi(u'Uptime',    html_esc(uptime_v)) +
        _mi(u'Platform',  html_esc(virt_v)) +
        _mi(u'PRE file',  html_esc(os.path.basename(pre_file))) +
        _mi(u'POST file', html_esc(os.path.basename(post_file))) +
        _mi(u'Changed',   u'%d / %d parameters' % (n_chg_all, tot))
    )
 
    body = uformat(
        u'<div class="hdr"><div>'
        u'<h1>Compare &mdash; <span class="hl">{host}</span></h1>'
        u'<div class="hm">{meta}</div></div>'
        u'<span class="mbadge mcmp">COMPARE</span></div>'
        u'{scores}{attn}{fbar}'
        u'<div class="main"><div class="sec">'
        u'<div class="sttl">Parameter Diff'
        u'<span style="font-size:11px;color:var(--dim);font-weight:400;'
        u'text-transform:none;letter-spacing:0">'
        u'&nbsp;&mdash;&nbsp;left=PRE&nbsp;|&nbsp;right=POST</span></div>'
        u'{col_hdr}{rows}'
        u'</div></div>'
        u'<div class="foot">'
        u'<span>PRE: {pre} &bull; POST: {post}</span>'
        u'<span>Python {pyv} &bull; rhel_pre_post_compare_checks v{ver}</span>'
        u'</div>',
        host=html_esc(host),
        meta=meta_rows,
        pre=html_esc(os.path.basename(pre_file)),
        post=html_esc(os.path.basename(post_file)),
        scores=scores, attn=attn, fbar=fbar,
        col_hdr=col_hdr, rows=rows_html,
        pyv=html_esc(PY_STR), ver=html_esc(VERSION)
    )
 
    doc = _wrap_html('Compare - %s - %s' % (host, ts_d), body)
    with open_utf8_w(html_path) as fh:
        fh.write(doc)
    
    # Set file permissions to 755
    set_permissions(html_path)
 
 
# ---------------------------------------------------------------------------
# USAGE / MAIN
# ---------------------------------------------------------------------------
 
def usage():
    print('%srhel_pre_post_compare_checks.py v%s%s  -  RHEL Pre/Post change-window health checks' % (BOLD, VERSION, RST))
    print()
    print('%sUSAGE:%s' % (BOLD, RST))
    print('  python rhel_pre_post_compare_checks.py {pre|post|compare} [pre.csv post.csv]')
    print()
    print('%sEXAMPLES:%s' % (BOLD, RST))
    print('  python rhel_pre_post_compare_checks.py pre')
    print('  python rhel_pre_post_compare_checks.py post')
    print('  python rhel_pre_post_compare_checks.py compare')
    print('  python rhel_pre_post_compare_checks.py compare %s/pre_HOST_TS.csv %s/post_HOST_TS.csv' % (OUTDIR, OUTDIR))
    print()
    print('%sOUTPUT:%s  %s/' % (BOLD, RST, OUTDIR))
 
 
def main():
    if len(sys.argv) < 2 or sys.argv[1] in ('-h', '--help'):
        usage()
        sys.exit(0 if len(sys.argv) > 1 else 2)
 
    mode = sys.argv[1].lower()
    if mode not in ('pre', 'post', 'compare'):
        log_error("Unknown mode: '%s'" % sys.argv[1])
        usage()
        sys.exit(2)
 
    host = ''
    try:
        host = socket.gethostname().split('.')[0]
    except Exception:
        host = 'unknown'
 
    ts = time.strftime('%Y%m%d_%H%M%S')
 
    if os.geteuid() != 0:
        log_warn('Not running as root - some checks may be incomplete.')
 
    try:
        os.makedirs(OUTDIR)
        # Set directory permissions to 755
        set_permissions(OUTDIR)
    except OSError:
        pass  # already exists - set permissions anyway
        set_permissions(OUTDIR)
 
    print()
    print('%s%s%s' % (BOLD, '=' * 54, RST))
    print('%s  RHEL Pre/Post Checks v%s   Python %s%s' % (BOLD, VERSION, PY_STR, RST))
    print('%s  %s%s' % (BOLD, time.strftime('%Y-%m-%d %H:%M:%S'), RST))
    print('%s%s%s' % (BOLD, '=' * 54, RST))
    print('  Host : %s%s%s' % (CYN, host, RST))
    print('  Mode : %s%s%s' % (CYN, mode.upper(), RST))
 
    if mode == 'compare':
        pre_file  = sys.argv[2] if len(sys.argv) > 2 else None
        post_file = sys.argv[3] if len(sys.argv) > 3 else None
        do_compare(ts, host, pre_file, post_file)
    else:
        do_prepost(mode, ts, host)
 
 
if __name__ == '__main__':
    main()
 
 
