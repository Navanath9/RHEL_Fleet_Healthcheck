#!/bin/sh
# -*- coding: utf-8 -*-
# consolidate_pre_post_compare - RHEL Consolidated Pre/Post Health Check Script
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
import difflib
import glob
import io
import json
import os
import re
import sys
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
	
VERSION    = '1.0'
INDIR      = '/tmp/all_pre_post_reports'
OUTDIR     = '/tmp/consolidated_reports'
DEFAULT_PATTERN_THRESHOLD = 90   # % of servers a change must appear on to be fleet-wide

"""
consolidate_pre_post_compare.py  --  Fleet-level consolidated pre/post reporting
=======================================================================
Reads all individual server CSV files produced by
rhel_prepost_compare_checks_final.py from a central directory,
and produces a single consolidated HTML report + CSV dataset covering
the entire fleet — in PRE, POST, or COMPARE mode.

USAGE
-----
  python consolidate_pre_post_compare.py pre
  python consolidate_pre_post_compare.py post
  python consolidate_pre_post_compare.py compare
  python consolidate_pre_post_compare.py compare --pattern-threshold 80

  # Override input directory (optional — defaults to /tmp/all_pre_post_reports/):
  python consolidate_pre_post_compare.py pre     /tmp/all_pre_post_reports/
  python consolidate_pre_post_compare.py post    /tmp/all_pre_post_reports/
  python consolidate_pre_post_compare.py compare /tmp/all_pre_post_reports/

OUTPUT  (in /tmp/consolidated_reports/)
-------
  consolidated_pre_<TS>.html / .csv
  consolidated_post_<TS>.html / .csv
  consolidated_compare_<TS>.html
  consolidated_compare_<TS>_summary.csv      (one row per server)
  consolidated_compare_<TS>_detail.csv       (one row per check per server)

LOGIC
-----
  - Reads status column DIRECTLY from CSV — does not re-evaluate raw output
  - Parameter matching uses EXACT string from CSV (no fuzzy matching)
  - Server RAG: RED if any CHANGED_STATUS; AMBER if any CHANGED_OUTPUT; else GREEN
  - Fleet-wide patterns: parameter changed on >= threshold% of servers → badge only
  - Missing PRE or POST = INCOMPLETE always (never GREEN/AMBER/RED)
  - Multiple files per host: latest POST, then most recent PRE before that POST

PYTHON COMPATIBILITY
--------------------
  RHEL 6 = Python 2.6, RHEL 7 = Python 2.7, RHEL 8/9 = Python 3.6+
  No f-strings, no str.removesuffix, no open(encoding=), no subprocess.run,
  no collections.Counter, no {}-style auto-numbering in .format()
"""

# ─────────────────────────────────────────────────────────────────────────────
# COMPAT HELPERS  (identical pattern to existing per-server script)
# ─────────────────────────────────────────────────────────────────────────────
def html_esc(s):
    if s is None:
        return u''
    if PY2:
        if isinstance(s, bytes):
            s = s.decode('utf-8','replace')
        elif not isinstance(s, unicode_type):
            s = unicode_type(s)
    s = s.replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')
    s = s.replace('"','&quot;').replace("'","&#39;")
    return s

def he(s):
    """Short alias for html_esc."""
    return html_esc(s)

def u(s):
    if PY2:
        if isinstance(s, bytes):
            return s.decode('utf-8','replace')
        return s if isinstance(s, unicode_type) else unicode_type(s)
    return s if s is not None else ''

def to_str(v):
    if PY2 and isinstance(v, bytes):
        return v.decode('utf-8','replace')
    return v if v is not None else ''

def open_utf8_r(path):
    return io.open(path, mode='r', encoding='utf-8', errors='replace')

def open_utf8_w(path):
    return io.open(path, mode='w', encoding='utf-8')

def csv_open_read(path):
    if PY2:
        return open(path, 'rb')
    return io.open(path, mode='r', newline='', encoding='utf-8', errors='replace')

def csv_open_write(path):
    if PY2:
        return open(path, 'wb')
    return io.open(path, mode='w', newline='', encoding='utf-8')

def set_permissions(path, mode=0o755):
    try:
        os.chmod(path, mode)
    except Exception:
        pass

def _log(msg):
    print('%s[INFO]%s  %s' % (CYN, RST, msg))

def _ok(msg):
    print('%s[OK]%s    %s' % (GRN, RST, msg))

def _warn(msg):
    print('%s[WARN]%s  %s' % (YLW, RST, msg))

def _err(msg):
    sys.stderr.write('%s[ERROR]%s %s\n' % (RED, RST, msg))

def _step(msg):
    print('%s>>> %s%s' % (BOLD, msg, RST))


# ─────────────────────────────────────────────────────────────────────────────
# CSV READING
# ─────────────────────────────────────────────────────────────────────────────
def _read_csv(path):
    """
    Read a pipe-delimited CSV produced by rhel_prepost_compare_checks_final.py.
    Returns list of dicts.  All values are str (unicode in Py2).
    """
    rows = []
    try:
        with csv_open_read(path) as fh:
            reader = csv.DictReader(fh, delimiter='|', quotechar='"')
            for row in reader:
                clean = {}
                for k, v in row.items():
                    k2 = to_str(k).strip().strip('"') if k else ''
                    v2 = to_str(v).strip()            if v else ''
                    clean[k2] = v2
                rows.append(clean)
    except Exception as exc:
        _warn('Cannot read %s: %s' % (path, exc))
    return rows


def _write_csv(path, fields, rows):
    """Write pipe-delimited CSV.  Py2/Py3 compatible."""
    try:
        with csv_open_write(path) as fh:
            if PY2:
                fields_b = [f.encode('utf-8') if isinstance(f,unicode_type) else f
                            for f in fields]
                header = b'|'.join(b'"%s"' % f for f in fields_b)
                fh.write(header + b'\n')
                w = csv.DictWriter(fh, fieldnames=fields_b,
                                   delimiter=b'|', quotechar=b'"',
                                   quoting=csv.QUOTE_ALL, lineterminator='\n')
                for row in rows:
                    rb = {}
                    for f, fb in zip(fields, fields_b):
                        v = row.get(f, '')
                        rb[fb] = (v.encode('utf-8') if isinstance(v,unicode_type)
                                  else (str(v) if v is not None else b''))
                    w.writerow(rb)
            else:
                header = '|'.join('"%s"' % f for f in fields)
                fh.write(header + '\n')
                w = csv.DictWriter(fh, fieldnames=fields,
                                   delimiter='|', quotechar='"',
                                   quoting=csv.QUOTE_ALL, lineterminator='\n')
                for row in rows:
                    w.writerow({f: to_str(row.get(f,'')) for f in fields})
        set_permissions(path)
        return True
    except Exception as exc:
        _err('Cannot write CSV %s: %s' % (path, exc))
        return False


# ─────────────────────────────────────────────────────────────────────────────
# FILENAME PARSING
# ─────────────────────────────────────────────────────────────────────────────
_FNAME_RE = re.compile(r'^(pre|post)_(.+)_(\d{8})_(\d{6})\.csv$', re.IGNORECASE)

def parse_filename(fname):
    """
    Parse  pre_hostname_YYYYMMDD_HHMMSS.csv
    Returns (mode, hostname, ts_str) or None.
    """
    m = _FNAME_RE.match(os.path.basename(fname))
    if not m:
        return None
    return m.group(1).lower(), m.group(2).lower(), m.group(3) + '_' + m.group(4)

def ts_fmt(ts):
    """20260222_091500  →  2026-02-22 09:15:00"""
    m = re.match(r'(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})', ts or '')
    if m:
        g = m.groups()
        return '%s-%s-%s %s:%s:%s' % (g[0],g[1],g[2],g[3],g[4],g[5])
    return ts or ''


# ─────────────────────────────────────────────────────────────────────────────
# FILE DISCOVERY
# ─────────────────────────────────────────────────────────────────────────────
def discover_files(indir, mode):
    """
    Scan indir for CSV files matching `mode` (pre/post/both).
    Returns dict: hostname → list of (ts_str, filepath) sorted by ts ascending.
    """
    pattern = os.path.join(indir, '%s_*.csv' % mode) if mode != 'both' \
              else os.path.join(indir, '*.csv')
    found   = {}
    for path in sorted(glob.glob(pattern)):
        parsed = parse_filename(path)
        if not parsed:
            continue
        fmode, host, ts = parsed
        if mode != 'both' and fmode != mode:
            continue
        if host not in found:
            found[host] = []
        found[host].append((ts, path))
    for host in found:
        found[host].sort(key=lambda x: x[0])
    return found


def match_pre_post_pairs(indir):
    """
    For each hostname, find:
      - latest POST file
      - most recent PRE file whose timestamp <= POST timestamp

    Returns dict: hostname → {'pre': path|None, 'post': path|None,
                               'pre_ts': str, 'post_ts': str,
                               'state': 'COMPLETE'|'MISSING_PRE'|'MISSING_POST'}
    """
    pre_map  = discover_files(indir, 'pre')
    post_map = discover_files(indir, 'post')
    all_hosts = set(list(pre_map.keys()) + list(post_map.keys()))
    pairs = {}
    for host in sorted(all_hosts):
        pre_files  = pre_map.get(host,  [])  # sorted by ts asc
        post_files = post_map.get(host, [])  # sorted by ts asc

        if not post_files:
            # No POST file
            latest_pre = pre_files[-1] if pre_files else (None, None)
            pairs[host] = {
                'pre':      latest_pre[1],
                'post':     None,
                'pre_ts':   latest_pre[0] or '',
                'post_ts':  '',
                'state':    'MISSING_POST',
            }
            continue

        # Latest POST
        post_ts, post_path = post_files[-1]

        if not pre_files:
            pairs[host] = {
                'pre':     None,
                'post':    post_path,
                'pre_ts':  '',
                'post_ts': post_ts,
                'state':   'MISSING_PRE',
            }
            continue

        # Most recent PRE that precedes (or equals) POST timestamp
        eligible = [(ts, p) for (ts, p) in pre_files if ts <= post_ts]
        if eligible:
            pre_ts, pre_path = eligible[-1]
        else:
            # All PRE files are newer than POST — use the oldest PRE as best effort
            pre_ts, pre_path = pre_files[0]
            _warn('Host %s: all PRE files are newer than POST. '
                  'Using oldest PRE (%s) as best-effort.' % (host, pre_ts))

        pairs[host] = {
            'pre':     pre_path,
            'post':    post_path,
            'pre_ts':  pre_ts,
            'post_ts': post_ts,
            'state':   'COMPLETE',
        }
    return pairs


# ─────────────────────────────────────────────────────────────────────────────
# STATUS / RAG helpers
# ─────────────────────────────────────────────────────────────────────────────
_STATUS_PRIORITY = {'CRIT': 3, 'WARN': 2, 'OK': 1, 'INFO': 0}

def server_rag_prepost(rows):
    """
    Determine server RAG from a list of check rows (PRE or POST mode).
    Returns 'RED', 'AMBER', or 'GREEN'.
    """
    worst = 0
    for r in rows:
        s = (r.get('status','') or '').upper()
        worst = max(worst, _STATUS_PRIORITY.get(s, 0))
    if worst >= 3:
        return 'RED'
    if worst >= 2:
        return 'AMBER'
    return 'GREEN'


# ─────────────────────────────────────────────────────────────────────────────
# SMART SUPPRESSION ENGINE
# Derived from real-world fleet data analysis.  Each rule is documented with
# the exact false-positive pattern it eliminates and the signal it preserves.
# ─────────────────────────────────────────────────────────────────────────────

# VOLATILE_SUPPRESS: always suppress — output changes every run, zero signal.
# Adding a parameter here causes its change to be reclassified NOCHANGE and
# a SUPPRESSED_VOLATILE badge shown in the UI (not hidden — visible but grey).
_VOLATILE_SUPPRESS = frozenset([
    # NTP / Current time — date/time string always differs between PRE and POST.
    # A clock-skew issue is caught by NTP sync status, not this raw timestamp.
    ('NTP', 'Current time'),
    # SYSTEM / Uptime — minute counter always increments.  A RESET (i.e. reboot)
    # is caught by "Last reboot" which compares the boot timestamp.
    ('SYSTEM', 'Uptime'),
    # NTP / Chrony sources — poll counters and LastRx always differ every run.
    # Real NTP health is caught by 'NTP/Chrony sync status'. Suppress sources entirely.
    ('NTP', 'Chrony sources'),
])

# Human-readable suppression reason shown in the UI badge tooltip.
# Keyed by (section, parameter).  Used by _smart_normalise() and the HTML renderer.
_SUPPRESS_REASON = {
    ('NTP', 'Current time'):
        'Timestamp always differs between PRE and POST — not a meaningful change.',
    ('SYSTEM', 'Uptime'):
        'Uptime counter increments every minute — suppressed. '
        'A reboot is caught by "Last reboot".',
    ('NTP', 'NTP sync status'):
        '"when" (poll age) and "jitter" columns suppressed — they fluctuate each poll. '
        'reach=377 and offset are checked.',
    ('NTP', 'Chrony sources'):
        'Chrony sources fully suppressed — poll counters and LastRx always change '
        'every poll cycle. NTP health is tracked via NTP/Chrony sync status instead.',
    ('NTP', 'NTP/Chrony sync status'):
        '"System time", "Root dispersion", "RMS offset" suppressed — '
        'sub-millisecond fluctuation. Reference ID and Stratum are checked.',
    ('FILESYSTEMS', 'Filesystem usage (df -hP)'):
        '"Used/Avail" columns suppressed when Use% is unchanged — '
        '1 MB log-write churn. Use% crossings are flagged.',
    ('FILESYSTEMS', 'Inode utilization (df -Pi)'):
        '"IUsed/IFree" suppressed when IUse% unchanged — '
        '/tmp inode count fluctuates. IUse% crossings are flagged.',
    ('SECURITY', 'Audit filesystem headroom'):
        '"Used/Avail" suppressed when Use% unchanged — '
        'audit log write churn. Use% crossings flagged.',
    ('SERVICES', 'Service status (SysV)'):
        '"Memory", "CPU", "Tasks" suppressed — normal runtime variation. '
        'Service state (running/stopped/failed) is checked.',
    ('SECURITY', 'Auditd state'):
        '"Memory", "CPU", "Tasks" suppressed. Memory bucketed to 50 MB — '
        'small fluctuations hidden, large growth flagged. '
        'Active state is checked.',
    ('NETWORKING', 'CRC Errors on interfaces'):
        '"fdir_miss" (flow director HW miss counter) stripped — increments '
        'continuously and is not a real error. All other counters including '
        'rx_crc_errors, fcoe_bad_fccrc, rx_fcs_errors and rx_errors are compared.',
    ('FILESYSTEMS', 'CIFS/SMB accessibility (ls -ltr)'):
        'Item count and newest-file timestamp suppressed — change every run on a '
        'healthy mount. Mount status (VALIDATED/HUNG/ERROR) is compared.',
}

# ─────────────────────────────────────────────────────────────────────────────
# SHARED NORMALISATION ENGINE  (ported verbatim from rhel_prepost_checks_v5.py)
# Both this script and the per-server script now use the same normalize_output()
# so rules only need maintaining in one place.
# ─────────────────────────────────────────────────────────────────────────────

def normalize_output(output, section, parameter):
    """Normalize output by removing time-dependent values that are expected to change.
    Ported from rhel_prepost_checks_v5.py — identical logic, single source of truth.
    """
    if not output:
        return output

    ignore_patterns = {
        'SYSTEM': {
            'Uptime':       r'.*',
            'Current time': r'.*',
        },
        'NTP': {
            'Current time': r'.*',
        },
        'NETWORKING': {},
        'FILESYSTEMS': {},
        'SERVICES': {
            'Chkconfig list (head)': None,
        },
        'STORAGE': {},
        'PATCHING': {},
        'AGENTS': {},
    }

    if section in ignore_patterns:
        if parameter in ignore_patterns[section]:
            pattern = ignore_patterns[section][parameter]
            if pattern == r'.*':
                return '[TIME_DEPENDENT_VALUE]'

    normalized = output

    # ── Global timestamp / PID strip ─────────────────────────────────────────
    normalized = re.sub(r'\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}', '[TIMESTAMP]', normalized)
    normalized = re.sub(r'\d{8}_\d{6}', '[TIMESTAMP]', normalized)
    normalized = re.sub(r'[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}(:\d{2})?', '[TIMESTAMP]', normalized)
    normalized = re.sub(r'[A-Z][a-z]{2}\s+[A-Z][a-z]{2}\s+\d{1,2}\s+\d{4}(\s+\d{2}:\d{2}:\d{2})?', '[TIMESTAMP]', normalized)
    normalized = re.sub(r'\b\d{1,2}\s+[A-Z][a-z]{2}\s+\d{4}(\s+\d{2}:\d{2}:\d{2})?\b', '[TIMESTAMP]', normalized)
    normalized = re.sub(r'\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+\d{1,2}:\d{2}\b', '[TIMESTAMP]', normalized)
    normalized = re.sub(r'\b(\d{1,2}:\d{2}:\d{2})\b(?!:[0-9a-fA-F0-9])', '[TIME]', normalized)
    normalized = re.sub(r'msg=audit\(\d+\.\d+:\d+\)', 'msg=audit([TS])', normalized)
    normalized = re.sub(r'(?m)^\s*(Memory|CPU|Tasks|CGroup|Drop-In|Loaded|Active|Docs|Process|Main PID|Control):.*$', '', normalized)
    normalized = re.sub(r'\b(a[0-9]|ppid|pid|ses)=(?:0x)?[0-9a-f]{5,}\b', r'\1=[ADDR]', normalized)
    normalized = re.sub(r'\bpid=\d+\b', 'pid=[PID]', normalized)
    normalized = re.sub(r'\bino=\d+\b', 'ino=[INO]', normalized)
    normalized = re.sub(r'\binode=\d+\b', 'inode=[INO]', normalized)
    normalized = re.sub(r'(?<=[./])\d{4,7}(?=[./])', '[PID]', normalized)
    normalized = re.sub(r'(?m)^\s*\d+\s+\d+\s+\d+\s+\d+\s+', '', normalized)
    normalized = re.sub(r'(?m)^\s{0,6}\d{1,7}\s{1,7}\d{1,7}\s+(\S)', r'\1', normalized)
    normalized = re.sub(r'(?i)\(uptime:[^)]*\)', '(uptime:[DURATION])', normalized)
    normalized = re.sub(r'(?i)last\s+check\s*:\s*\d+\w*', 'last check: [TIME]', normalized)

    # ── NTP / Chrony normalisation ────────────────────────────────────────────
    # 3 signals only: peer name + marker, reach bucket, offset severity bucket
    # Everything else (poll, LastRx, stratum, raw offset numbers) is stripped.
    if 'NTP' in section.upper() or 'ntp' in parameter.lower() or 'chrony' in parameter.lower():
        lines = normalized.split('\n')

        # ntpq -pn table
        is_ntpq = any('remote' in l.lower() and 'refid' in l.lower() for l in lines)
        if is_ntpq:
            peer_summaries = []
            for line in lines:
                line_s = line.strip()
                if not line_s or line_s.startswith('remote') or line_s.startswith('='):
                    continue
                marker = line_s[0] if line_s[0] in ('*', '+', '-', 'x') else ' '
                parts = line_s[1:].split() if line_s[0] in ('*', '+', '-', 'x') else line_s.split()
                if len(parts) < 9:
                    continue
                remote = parts[0]
                try:
                    reach_val = int(parts[6], 8)
                except ValueError:
                    reach_val = -1
                try:
                    offset_ms = float(parts[7])
                except (ValueError, IndexError):
                    offset_ms = 0.0
                if reach_val == 255:
                    reach_label = 'OK(377)'
                elif reach_val == 0:
                    reach_label = 'UNREACHABLE(0)'
                elif reach_val > 0:
                    reach_label = 'DEGRADED(%s)' % parts[6]
                else:
                    reach_label = 'UNKNOWN'
                abs_off = abs(offset_ms)
                if abs_off <= 50.0:
                    off_label = 'OK(<=50ms)'
                elif abs_off <= 100.0:
                    off_label = 'WARN(<=100ms)'
                elif abs_off < 500.0:
                    off_label = 'WARN(<500ms)'
                else:
                    off_label = 'CRIT(>=500ms)'
                peer_summaries.append('peer=%s marker=%s reach=%s offset=%s' % (
                    remote, marker, reach_label, off_label))
            normalized = '\n'.join(sorted(peer_summaries)) if peer_summaries else normalized

        # chronyc sources — strip poll, LastRx, stratum; bucket offset/reach
        elif 'source' in parameter.lower() or 'Chrony sources' in parameter:
            src_lines = []
            for line in lines:
                ls = line.strip()
                if not ls or ls.startswith('=') or ls.startswith('MS') or ls.startswith('2') or ls.startswith('-'):
                    continue
                # Format: ^+ servername  stratum  poll  reach  LastRx  offset[smeared] +/- err
                m2 = re.match(r'^(..)\s*(\S+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(.*)', ls)
                if m2:
                    ms_field = m2.group(1).strip() or ' '
                    name2    = m2.group(2).rstrip('>')  # strip chronyc truncation mark
                    # groups 3=stratum 4=poll stripped; 5=reach 6=LastRx stripped
                    reach2   = m2.group(5)
                    reach_lbl = 'OK(377)' if reach2 == '377' else (
                        'UNREACHABLE(0)' if reach2 == '0' else 'DEGRADED(%s)' % reach2)
                    # Offset: extract lead value from rest2, bucket it
                    rest2 = m2.group(7).strip()
                    off_m = re.match(r'([+-]?\d+(?:\.\d+)?)(ns|us|ms|s)', rest2)
                    if off_m:
                        try:
                            v = float(off_m.group(1)); u2 = off_m.group(2)
                            if u2 == 'ns': v /= 1000000.0
                            elif u2 == 'us': v /= 1000.0
                            elif u2 == 'ms': v /= 1000.0
                            av = abs(v)
                            if av <= 0.05: off_lbl = 'OK(<=50ms)'
                            elif av <= 0.5: off_lbl = 'WARN(<=500ms)'
                            else: off_lbl = 'CRIT(>500ms)'
                        except ValueError:
                            off_lbl = rest2[:20]
                    else:
                        off_lbl = rest2[:20]
                    src_lines.append('%s %s reach=%s offset=%s' % (
                        ms_field, name2, reach_lbl, off_lbl))
                else:
                    src_lines.append(ls)
            if src_lines:
                normalized = '\n'.join(sorted(src_lines))
            return normalized

        # chronyc tracking — keep only Reference ID, Leap status, System time bucket
        else:
            kept = []
            for line in lines:
                line_low = line.lower()
                if (re.search(r'reference\s+id', line_low) or
                        re.search(r'system\s+time', line_low) or
                        re.search(r'leap\s+status', line_low) or
                        re.search(r'sync\s+state', line_low) or
                        re.search(r'synchronized', line_low)):
                    if 'system time' in line_low:
                        m = re.search(r'([+-]?\d+\.?\d*)\s*(seconds?|ms|us)', line, re.IGNORECASE)
                        if m:
                            try:
                                val = float(m.group(1)); unit = m.group(2).lower()
                                if 'ms' in unit: val /= 1000.0
                                elif 'us' in unit: val /= 1000000.0
                                abs_v = abs(val)
                                if abs_v <= 0.05: label = '[OFFSET_OK]'
                                elif abs_v <= 0.5: label = '[OFFSET_WARN]'
                                else: label = '[OFFSET_CRIT]'
                                kept.append(re.sub(r'(?i)[+-]?\d+\.?\d*\s*(seconds?|ms|us)', label, line))
                            except ValueError:
                                kept.append(line)
                        else:
                            kept.append(line)
                    else:
                        kept.append(line)
            normalized = '\n'.join(kept) if kept else normalized

    # ── Filesystem normalisation ──────────────────────────────────────────────
    if 'FILESYSTEM' in section.upper() or 'filesystem' in parameter.lower():
        lines = normalized.split('\n')
        filtered_lines = []
        for line in lines:
            ls = line.strip()
            if not ls:
                continue
            parts = ls.split()
            device = parts[0] if parts else ''
            is_block = device.startswith('/')
            is_nfs   = (':/' in device) and (not device.startswith('/'))
            if not (is_block or is_nfs):
                continue
            filtered_lines.append(re.sub(r'[ \t]+', ' ', ls))
        if 'inode' in parameter.lower() or 'df -pi' in parameter.lower():
            inode_lines = []
            for line in filtered_lines:
                ls = line.strip()
                if not ls:
                    continue
                if ls.lower().startswith('filesystem') or 'inodes' in ls.lower():
                    inode_lines.append(ls); continue
                parts = ls.split()
                if len(parts) >= 5:
                    pct_str = None; mount = ''
                    for j, tok in enumerate(parts[1:], 1):
                        if tok.endswith('%'):
                            pct_str = tok.rstrip('%')
                            if j + 1 < len(parts): mount = parts[j + 1]
                            break
                    if pct_str is not None:
                        try:
                            pct = int(pct_str)
                            bucket = 'OK' if pct < 80 else ('WARN' if pct < 90 else 'CRIT')
                            inode_lines.append('%s [INODE_COUNTS] %s%% [%s] %s' % (
                                parts[0], pct_str, bucket, mount))
                        except ValueError:
                            inode_lines.append(ls)
                    else:
                        inode_lines.append(ls)
                else:
                    inode_lines.append(ls)
            filtered_lines = inode_lines
        normalized = '\n'.join(l for l in filtered_lines if l)

    # ── CIFS accessibility ────────────────────────────────────────────────────
    if parameter == 'CIFS/SMB accessibility (ls -ltr)':
        normalized = re.sub(r'^(\s*ACCESSIBLE)\s*\|.*$', r'\1', normalized, flags=re.MULTILINE)

    # ── Ping RTT ──────────────────────────────────────────────────────────────
    if 'NETWORK' in section.upper() and any(w in parameter.lower() for w in ('route', 'ping', 'dns', 'gateway')):
        normalized = re.sub(r'time=\d+\.?\d*\s*ms', 'time=[RTT]', normalized)
        normalized = re.sub(r'rtt\s+min/avg/max[^\n]*', 'rtt=[RTT]', normalized)
        normalized = re.sub(r'\d+\.\d+/\d+\.\d+/\d+\.\d+/\d+\.\d+\s*ms', '[RTT]', normalized)

    # ── NIC counters ──────────────────────────────────────────────────────────
    if 'NIC' in parameter or ('NETWORK' in section.upper() and 'counter' in parameter.lower()):
        lines = normalized.split('\n')
        filtered_lines = []; skip_iface = False
        for line in lines:
            iface_match = re.match(r'^\d+:\s+(\S+):', line)
            if iface_match:
                skip_iface = (iface_match.group(1).rstrip(':') == 'lo')
                if not skip_iface:
                    filtered_lines.append(line)
            elif not skip_iface and line.strip():
                pass
        normalized = '\n'.join(filtered_lines)
    elif 'NETWORK' in section.upper() or 'network' in parameter.lower() or 'interface' in parameter.lower():
        normalized = re.sub(r'RX bytes:\d+', 'RX bytes:[BYTES]', normalized)
        normalized = re.sub(r'TX bytes:\d+', 'TX bytes:[BYTES]', normalized)
        normalized = re.sub(r'RX packets:\d+', 'RX packets:[PKTS]', normalized)
        normalized = re.sub(r'TX packets:\d+', 'TX packets:[PKTS]', normalized)

    # ── CRC Errors on interfaces ─────────────────────────────────────────────
    # Strip fdir_miss (Intel flow-director HW counter — always incrementing, not
    # a real network error).  All other counters (rx_crc_errors, fcoe_bad_fccrc,
    # rx_fcs_errors, rx_errors, tx_errors, etc.) are kept and compared so that
    # any real cable/SFP error is detected.
    if section == 'NETWORKING' and parameter == 'CRC Errors on interfaces':
        norm_lines = []
        for line in normalized.split('\n'):
            # Strip lines whose counter name is exactly 'fdir_miss'
            # (may appear as '     fdir_miss: 12345' with leading whitespace)
            ls = line.strip()
            if re.match(r'fdir_miss\s*:', ls):
                continue  # suppress — not a real error counter
            norm_lines.append(line)
        normalized = '\n'.join(norm_lines)

    # ── Team health ───────────────────────────────────────────────────────────
    if section == 'NETWORKING' and parameter == 'Team health':
        normalized = re.sub(r'\[down count:\s*\d+\]', '[down count: N]', normalized)

    # ── iSCSI session normalization ───────────────────────────────────────────
    if 'ISCSI' in section.upper() or 'iscsi' in parameter.lower():
        normalized = re.sub(r'\[\d+\]', '[SID]', normalized)
        normalized = re.sub(r'tcp:\[\S+:\d+,\d+\]', 'tcp:[PORTAL]', normalized)

    # ── Multipath ─────────────────────────────────────────────────────────────
    if 'multipath' in parameter.lower() or 'STORAGE' in section.upper():
        normalized = re.sub(r'(?i)last check:\s+[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\s+\d{4}',
                           'last check: [TIME]', normalized)
        normalized = re.sub(r'(?i)last check:\s+\d+\s+\w+\s+ago',
                           'last check: [TIME] ago', normalized)

    # ── Service status (SysV) ─────────────────────────────────────────────────
    if 'service' in parameter.lower() and 'status' in parameter.lower():
        lines = normalized.split('\n'); svc_states = {}
        for line in lines:
            line_s = line.strip()
            if not line_s: continue
            m = re.match(r'\[\s*([+\-?])\s*\]\s+(\S+)', line_s)
            if m:
                marker2, svc = m.group(1), m.group(2)
                svc_states[svc] = {'+ ': 'running', '-': 'stopped', '?': 'unknown'}.get(marker2, marker2)
            else:
                line_s = re.sub(r'(?i)\(pid\s+\d+\)', '(pid [PID])', line_s)
                svc_states[line_s] = ''
        if svc_states:
            normalized = '\n'.join(
                ('%s: %s' % (s, svc_states[s]) if svc_states[s] else s)
                for s in sorted(svc_states))

    # ── Agent state ───────────────────────────────────────────────────────────
    if 'AGENT' in section.upper() or 'agent' in parameter.lower():
        state_word = None
        for line in output.split('\n'):
            ls = line.strip()
            if re.search(r'unit.*not.*found|no such unit', ls, re.IGNORECASE):
                state_word = 'not-found'; break
            m_active = re.search(
                r'\bActive:\s*(active|inactive|failed)\s*\(([^)]+)\)', ls, re.IGNORECASE)
            if m_active:
                main_st, sub_st = m_active.group(1).lower(), m_active.group(2).lower()
                state_word = 'running' if (main_st == 'active' and sub_st in ('running', 'waiting')) else 'stopped'
                break
        if not state_word:
            for line in normalized.split('\n'):
                m = re.search(r'\b(running|stopped|inactive|failed|exited|dead|not-found)\b',
                              line.strip(), re.IGNORECASE)
                if m:
                    raw = m.group(1).lower()
                    state_word = 'running' if raw == 'running' else (
                        'not-found' if raw == 'not-found' else 'stopped')
                    break
        normalized = state_word if state_word else 'unknown'

    # ── Duration / uptime ─────────────────────────────────────────────────────
    normalized = re.sub(r'up\s+\d+\s+day[s]?,?\s+\d+:\d+', 'up [DURATION]', normalized)
    normalized = re.sub(r'up\s+\d+:\d+', 'up [DURATION]', normalized)
    normalized = re.sub(r'up\s+\d+\s+day[s]?', 'up [DURATION]', normalized)
    normalized = re.sub(r'up\s+\d+\s+min', 'up [DURATION]', normalized)
    normalized = re.sub(r'up\s+\d+\s+week[s]?', 'up [DURATION]', normalized)
    normalized = re.sub(r'(?i)\bpid[:\s]+\d+', 'pid [PID]', normalized)
    normalized = re.sub(r'(?i)\(pid\s+\d+\)', '(pid [PID])', normalized)
    normalized = re.sub(r'load average:\s+\d+\.\d+,\s+\d+\.\d+,\s+\d+\.\d+',
                       'load average: [LOAD]', normalized)
    normalized = re.sub(r'\d+\s+users?', '[N] users', normalized)

    return normalized


def _smart_normalise(section, parameter, pre_out, post_out):
    """
    Apply smart suppression via the shared normalize_output() engine.
    Returns (norm_pre, norm_post, suppressed_reason_or_None).
    suppressed_reason is set only when raw outputs differ but normalised
    outputs are equal — meaning we suppressed a false positive.
    Also honours _VOLATILE_SUPPRESS for full-row suppression.
    """
    norm_pre  = normalize_output(pre_out  or '', section, parameter)
    norm_post = normalize_output(post_out or '', section, parameter)
    reason = None
    raw_differs = (pre_out or '').strip() != (post_out or '').strip()
    norm_same   = norm_pre.strip() == norm_post.strip()
    key = (section, parameter)
    if raw_differs and norm_same:
        reason = _SUPPRESS_REASON.get(key, 'Volatile field suppressed by smart-diff rule.')
    return norm_pre, norm_post, reason


def classify_change(pre_row, post_row):
    """
    Classify the change between a pre row and post row.
    Trusts the status column directly — does not re-evaluate raw output.
    Applies smart suppression rules before comparing output.

    Returns one of:
      NOCHANGE          — identical (or suppressed-to-identical)
      CHANGED_STATUS    — status column differs (always real)
      CHANGED_OUTPUT    — meaningful output change after normalisation
      NEW_IN_POST       — parameter present in POST only
      MISSING_IN_POST   — parameter present in PRE only
      SUPPRESSED_VOLATILE — fully volatile parameter (timestamp/uptime)
      SUPPRESSED_NOISE  — output changed but normalised form is identical
    """
    if pre_row is None:
        return 'NEW_IN_POST'
    if post_row is None:
        return 'MISSING_IN_POST'

    section   = (pre_row.get('section',   '') or '').strip()
    parameter = (pre_row.get('parameter', '') or '').strip()
    key = (section, parameter)

    pre_status  = (pre_row.get('status','')  or '').strip().upper()
    post_status = (post_row.get('status','') or '').strip().upper()
    if pre_status != post_status:
        return 'CHANGED_STATUS'

    pre_out  = (pre_row.get('output','')  or '').strip()
    post_out = (post_row.get('output','') or '').strip()

    # Fully volatile parameters — suppress without even looking at the output
    if key in _VOLATILE_SUPPRESS:
        if pre_out != post_out:
            return 'SUPPRESSED_VOLATILE'
        return 'NOCHANGE'

    if pre_out == post_out:
        return 'NOCHANGE'

    # Apply smart normalisation rules
    _, _, reason = _smart_normalise(section, parameter, pre_out, post_out)
    if reason is not None:
        return 'SUPPRESSED_NOISE'

    return 'CHANGED_OUTPUT'


def server_rag_compare(change_rows):
    """
    Determine server RAG from compare rows.
    RED   if any CHANGED_STATUS
    AMBER if any CHANGED_OUTPUT / NEW_IN_POST / MISSING_IN_POST
    GREEN if all NOCHANGE / SUPPRESSED_VOLATILE / SUPPRESSED_NOISE
    Suppressed changes do NOT affect RAG — they are shown for transparency only.
    """
    has_changed_status = False
    has_changed_output = False
    for r in change_rows:
        ch = r.get('change_type','')
        if ch == 'CHANGED_STATUS':
            has_changed_status = True
        elif ch in ('CHANGED_OUTPUT','NEW_IN_POST','MISSING_IN_POST'):
            has_changed_output = True
        # SUPPRESSED_VOLATILE / SUPPRESSED_NOISE deliberately excluded
    if has_changed_status:
        return 'RED'
    if has_changed_output:
        return 'AMBER'
    return 'GREEN'


# ─────────────────────────────────────────────────────────────────────────────
# WORD-LEVEL DIFF  (same algorithm as per-server script)
# ─────────────────────────────────────────────────────────────────────────────
def _word_diff(pre_text, post_text):
    """Returns (pre_html, post_html) with <mark> tags on changed words."""
    pre_tokens  = re.findall(r'\S+|\s+', pre_text  or '')
    post_tokens = re.findall(r'\S+|\s+', post_text or '')

    common_start = 0
    for i in range(min(len(pre_tokens), len(post_tokens))):
        if pre_tokens[i] == post_tokens[i]:
            common_start = i + 1
        else:
            break

    common_end = 0
    for i in range(1, min(len(pre_tokens)-common_start,
                          len(post_tokens)-common_start) + 1):
        if pre_tokens[-i] == post_tokens[-i]:
            common_end = i
        else:
            break

    def _build(tokens, mark_cls):
        parts = []
        for i, tok in enumerate(tokens):
            in_common = (i < common_start or
                         (common_end > 0 and i >= len(tokens) - common_end))
            if in_common:
                parts.append(he(tok))
            elif tok.strip():
                parts.append(u'<mark class="%s">%s</mark>' % (mark_cls, he(tok)))
            else:
                parts.append(he(tok))
        return u''.join(parts)

    return _build(pre_tokens, 'removed'), _build(post_tokens, 'added')


def _smart_diff_html(pre_text, post_text, section='', parameter=''):
    """
    Line-level diff with word highlighting on changed lines.
    Diffs on NORMALISED lines so noise columns (LastRx, poll, PIDs) never
    appear as highlighted changes — only meaningful signal is shown.
    Returns (pre_html, post_html).
    """
    norm_pre  = normalize_output(pre_text  or '', section, parameter)
    norm_post = normalize_output(post_text or '', section, parameter)

    norm_pre_lines  = norm_pre.split('\n')
    norm_post_lines = norm_post.split('\n')

    sm = difflib.SequenceMatcher(None, norm_pre_lines, norm_post_lines)
    pre_parts  = []
    post_parts = []

    def _pad(lst, n): return lst + [''] * (n - len(lst))

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == 'equal':
            continue
        if tag == 'replace':
            pre_block  = norm_pre_lines[i1:i2]
            post_block = norm_post_lines[j1:j2]
            maxlen = max(len(pre_block), len(post_block))
            pre_block  = _pad(pre_block,  maxlen)
            post_block = _pad(post_block, maxlen)
            for pl, ql in zip(pre_block, post_block):
                ph, qh = _word_diff(pl, ql)
                pre_parts.append(ph)
                post_parts.append(qh)
        elif tag == 'delete':
            for pl in norm_pre_lines[i1:i2]:
                if pl.strip():
                    pre_parts.append(u'<mark class="removed">%s</mark>' % he(pl))
                    post_parts.append(u'<span style="opacity:.35">&#x2205;</span>')
        elif tag == 'insert':
            for ql in norm_post_lines[j1:j2]:
                if ql.strip():
                    pre_parts.append(u'<span style="opacity:.35">&#x2205;</span>')
                    post_parts.append(u'<mark class="added">%s</mark>' % he(ql))

    pre_html  = u'\n'.join(pre_parts)  if pre_parts  else he(norm_pre  or '')
    post_html = u'\n'.join(post_parts) if post_parts else he(norm_post or '')
    return pre_html, post_html


# ─────────────────────────────────────────────────────────────────────────────
# ADVICE ENGINE  (subset — key patterns from per-server script)
# ─────────────────────────────────────────────────────────────────────────────
_ADVICE_DB = {
    ('SYSTEM','Hostname'):           {'changed': ('CRITICAL','Hostname changed. Verify: hostname -f. Update DNS, CMDB, monitoring, and SSL SANs.')},
    ('SYSTEM','OS Release'):         {'changed': ('WARNING', 'OS release changed. Confirm upgrade was planned. Check kernel/package compatibility.')},
    ('SYSTEM','Kernel'):             {'changed': ('WARNING', 'Kernel changed. Verify active kernel: uname -r. Reboot required to activate new kernel.')},
    ('SYSTEM','Last reboot'):        {'changed': ('CRITICAL','System rebooted. Verify this was planned. Check: last reboot; systemctl --failed.')},
    ('FILESYSTEMS','Read-only mounts'): {
        'new_entry': ('CRITICAL','Filesystem remounted READ-ONLY. DO NOT write. Check: dmesg | grep -i "remount\\|readonly\\|error".')},
    ('FILESYSTEMS','Filesystem usage >=90%'): {
        'new_entry': ('CRITICAL','Filesystem crossed 90%. Immediate: du -sh /* | sort -rh | head -20. Extend or clean up.'),
        'cleared':   ('INFO',    'Filesystem dropped below 90%. Monitor: df -hP.')},
    ('FILESYSTEMS','LVM PVs (pvs)'): {'changed': ('CRITICAL','LVM Physical Volume changed. Possible disk failure. DO NOT run vgreduce until checked.')},
    ('FILESYSTEMS','CIFS/SMB mounts inventory'): {
        'changed': ('WARNING',
            'CIFS/SMB mount list changed. Verify: mount | grep cifs. '
            'Check /etc/fstab CIFS entries and credential file permissions.'),
    },
    ('FILESYSTEMS','CIFS/SMB accessibility (ls -ltr)'): {
        'hung':    ('CRITICAL',
            'CIFS mount HUNG — kernel driver blocked waiting for unreachable server. '
            'Immediate: umount -l <mountpoint>; verify server-side share availability. '
            'Check: dmesg | grep -i cifs; /var/log/messages | grep CIFS.'),
        'error':   ('WARNING',
            'CIFS mount accessibility ERROR — ls -ltr failed (permission denied / share removed). '
            'Verify: smbclient -L //<server> -N; check credential file. '
            'Re-mount: umount <mp>; mount -a.'),
        'cleared': ('INFO',
            'CIFS accessibility RESTORED — previously failing mount is now accessible. '
            'Verify data integrity and application connectivity.'),
    },
    ('FILESYSTEMS','NFS reachability'): {
        'fail': ('CRITICAL',
            'NFS mount UNREACHABLE — stat -f timed out (stale handle or server down). '
            'Check: exportfs on NFS server; network path. '
            'Stale mount: umount -l <mp>; remount after server recovery.'),
    },
    ('FILESYSTEMS','fstab entries mounted'): {'missing': ('CRITICAL','fstab entry not mounted. Check: mount -a; dmesg | grep -i "mount\\|failed".')},
    ('STORAGE','Multipath status'):  {
        'failed':   ('CRITICAL','Multipath path FAILED. Check: multipath -ll; multipathd show topology.'),
        'degraded': ('WARNING', 'Multipath path degraded. Monitor: multipathd show paths.')},
    ('STORAGE','Disk Status (storcli / perccli / ssacli / mdadm)'): {
        'degraded': ('CRITICAL','RAID DEGRADED or FAILED. Check: storcli /c0 show; mdadm --detail /dev/md0.'),
        'rebuild':  ('WARNING', 'RAID rebuild in progress. Avoid heavy I/O. Monitor: cat /proc/mdstat.')},
    ('NETWORKING','IP Address & Subnet'): {'changed': ('CRITICAL','IP address changed. Update DNS, load balancer, firewall rules, and monitoring.')},
    ('NETWORKING','Default route & DNS + GW ping'): {
        'route': ('CRITICAL','Default route missing. Check: ip route show. Restore: ip route add default via <gw>.'),
        'gw':    ('WARNING', 'Gateway unreachable. Verify: ping <gw>; check switch port and VLAN.')},
    ('NETWORKING','Bond health'):    {
        'slave_down': ('CRITICAL','Bond slave DOWN. Redundancy lost. Check: cat /proc/net/bonding/<bond>; ethtool <slave>.'),
        'failover':   ('WARNING', 'Bond failover occurred. Investigate original primary interface.')},
    ('NETWORKING','NIC state DOWN'): {'down': ('CRITICAL','NIC DOWN. Bring up: ip link set <iface> up. Check cable, SFP, and switch port.')},
    ('NTP','NTP/Chrony sync status'):{'offset_crit': ('CRITICAL','NTP offset CRITICAL. Clock skew may cause auth failures. Check: chronyc tracking.')},
    ('SECURITY','SELinux mode'):     {
        'permissive': ('CRITICAL','SELinux PERMISSIVE. Re-enable: setenforce 1. Report to security team.'),
        'disabled':   ('CRITICAL','SELinux DISABLED. Set SELINUX=enforcing in /etc/selinux/config. Schedule reboot.')},
    ('SECURITY','Auditd state'):     {'stopped': ('CRITICAL','auditd STOPPED. Compliance logging halted. Restart: systemctl start auditd. Report to security team.')},
    ('SECURITY','PATH writable dirs'): {'new_entry': ('CRITICAL','Writable dir in PATH. Privilege escalation risk. chmod o-w <dir> immediately.')},
    ('ISCSI','iscsid service status'): {'stopped': ('CRITICAL','iscsid STOPPED. All iSCSI targets disconnected. Restart: systemctl start iscsid.')},
    ('ISCSI','iSCSI sessions'):      {'lost': ('CRITICAL','iSCSI session LOST. Filesystem may be unavailable. Check: iscsiadm -m session.')},
    ('BACKUP','System Backup Status'):{'failed': ('CRITICAL','Backup FAILED. System unprotected. Check agent logs and re-run backup.')},
    ('CLUSTERING','VCS cluster summary'): {'faulted': ('CRITICAL','VCS cluster FAULTED. Check: hastatus -sum. DO NOT failover without confirming app state.')},
    ('CLUSTERING','VCS service groups state'): {'faulted': ('CRITICAL','VCS service group FAULTED. Fix root cause before clearing: hares -clear.')},
    ('HARDWARE','Kernel/hardware errors today'): {
        'mce': ('CRITICAL','MCE (Machine Check Exception) detected. CPU/memory hardware fault. Escalate to vendor immediately.'),
        'io_error': ('CRITICAL','Disk I/O error in kernel log. DO NOT write to affected FS. Check: dmesg | grep -i "i/o error".')},
    ('PATCHING','Reboot required'):  {'required': ('WARNING', 'Reboot required post-patch. Schedule maintenance window.')},
    ('PATCHING','Last 20 installed packages'): {
        'installed': ('INFO','Package changes detected. Verify installed packages match change plan.'),
        'removed':   ('WARNING','Package removed. Confirm this was intended.')},
}

_DISRUPTIVE = frozenset([
    ('SYSTEM','Hostname'),('SYSTEM','Kernel'),('SYSTEM','Last reboot'),
    ('FILESYSTEMS','Read-only mounts'),('FILESYSTEMS','Filesystem usage >=90%'),
    ('FILESYSTEMS','LVM PVs (pvs)'),
    ('FILESYSTEMS','CIFS/SMB accessibility (ls -ltr)'),
    ('FILESYSTEMS','NFS reachability'),
    ('STORAGE','Multipath status'),('STORAGE','Disk Status (storcli / perccli / ssacli / mdadm)'),
    ('NETWORKING','IP Address & Subnet'),('NETWORKING','Bond health'),('NETWORKING','NIC state DOWN'),
    ('SECURITY','SELinux mode'),('SECURITY','Auditd state'),('SECURITY','PATH writable dirs'),
    ('ISCSI','iscsid service status'),('ISCSI','iSCSI sessions'),
    ('CLUSTERING','VCS cluster summary'),('CLUSTERING','VCS service groups state'),
    ('HARDWARE','Kernel/hardware errors today'),
])

_SME_SUFFIX = (u'\n\n\u26a0\ufe0f  DISRUPTIVE ACTION \u2014 '
               u'Consult SME/TRM BEFORE executing. '
               u'Do NOT proceed without change-window approval and rollback plan.')


def get_advice(section, parameter, change_type, pre_out, post_out):
    """Return (severity, text) or None.
    Never fires for SUPPRESSED_VOLATILE or SUPPRESSED_NOISE changes.
    """
    # Suppressed changes carry no advice — the suppression reason is the explanation
    if change_type in ('NOCHANGE', 'SUPPRESSED_VOLATILE', 'SUPPRESSED_NOISE'):
        return None

    key   = (section, parameter)
    rules = _ADVICE_DB.get(key, {})
    result = None
    post_low = (post_out or '').lower()

    # Pattern-match common sub-rules
    if key == ('FILESYSTEMS','Read-only mounts'):
        if post_out and 'no ' not in post_low and 'none' not in post_low:
            result = rules.get('new_entry')
    elif key == ('FILESYSTEMS','Filesystem usage >=90%'):
        if not post_out or 'none' in post_low or 'no filesystem' in post_low:
            result = rules.get('cleared')
        else:
            result = rules.get('new_entry')
    elif key == ('FILESYSTEMS','fstab entries mounted'):
        result = rules.get('missing')
    elif key == ('STORAGE','Multipath status'):
        if any(w in post_low for w in ('failed','faulty')):
            result = rules.get('failed')
        else:
            result = rules.get('degraded')
    elif key == ('STORAGE','Disk Status (storcli / perccli / ssacli / mdadm)'):
        if any(w in post_low for w in ('degraded','failed','missing','offline')):
            result = rules.get('degraded')
        elif 'rebuild' in post_low:
            result = rules.get('rebuild')
    elif key == ('NETWORKING','Default route & DNS + GW ping'):
        if any(w in post_low for w in ('no route','no default','route missing')):
            result = rules.get('route')
        else:
            result = rules.get('gw')
    elif key == ('NETWORKING','Bond health'):
        # Structured output (v5+) uses 'MII=DOWN'; raw /proc output uses 'mii status: down'
        if any(w in post_low for w in ('mii=down', 'mii status: down', 'no carrier')):
            result = rules.get('slave_down')
        elif 'link_fail=' in post_low and re.search(r'link_fail=[1-9]', post_low):
            # link_fail counter > 0 means slave has experienced historical flaps
            result = rules.get('failover')
        elif change_type != 'NOCHANGE':
            result = rules.get('failover')
    elif key == ('NETWORKING','NIC state DOWN'):
        result = rules.get('down')
    elif key == ('NTP','NTP/Chrony sync status'):
        # Only fire if Reference ID changed (failover) OR stratum worsened
        # NOT for micro-offset fluctuations (those are suppressed anyway)
        ref_changed = False
        str_changed = False
        pre_lines = (pre_out or '').split('\n')
        post_lines = (post_out or '').split('\n')
        def _val(lines, key_prefix):
            for l in lines:
                if l.strip().lower().startswith(key_prefix):
                    return l.split(':', 1)[-1].strip() if ':' in l else ''
            return ''
        pre_ref  = _val(pre_lines,  'reference id')
        post_ref = _val(post_lines, 'reference id')
        pre_str  = _val(pre_lines,  'stratum')
        post_str = _val(post_lines, 'stratum')
        pre_leap = _val(pre_lines,  'leap status')
        post_leap= _val(post_lines, 'leap status')
        if pre_ref and post_ref and pre_ref != post_ref:
            result = ('WARNING', 'NTP reference server changed (%s -> %s). Monitor: chronyc tracking.' % (pre_ref[:30], post_ref[:30]))
        elif pre_str and post_str and pre_str.isdigit() and post_str.isdigit():
            if int(post_str) > int(pre_str):
                result = ('WARNING', 'NTP stratum increased (%s -> %s). Clock quality degraded. Check: chronyc sources.' % (pre_str, post_str))
        elif post_leap and post_leap.lower() not in ('normal', ''):
            result = ('WARNING', 'NTP leap status: %s. Monitor for time sync issues.' % post_leap)
    elif key == ('NTP','Chrony sources'):
        # Fire if: any source dropped reach from 377, or server list changed
        pre_servers = {}
        post_servers = {}
        def _parse_chrony(text):
            servers = {}
            for line in (text or '').split('\n'):
                parts = line.strip().split()
                if len(parts) >= 5 and parts[0] and parts[0][0] in ('^', '*', '+', '?', 'x'):
                    flag = parts[0][0]
                    name = parts[1].rstrip('>')
                    try:
                        reach = int(parts[4])
                        servers[name] = {'flag': flag, 'reach': reach}
                    except (ValueError, IndexError):
                        pass
            return servers
        pre_s  = _parse_chrony(pre_out)
        post_s = _parse_chrony(post_out)
        lost   = set(pre_s.keys()) - set(post_s.keys())
        gained = set(post_s.keys()) - set(pre_s.keys())
        degraded = [n for n in post_s if post_s[n]['reach'] != 377 and pre_s.get(n, {}).get('reach') == 377]
        if degraded:
            result = ('WARNING', 'Chrony source(s) lost reach=377: %s. Check: chronyc sources -v.' % ', '.join(degraded[:3]))
        elif lost:
            result = ('INFO', 'Chrony server(s) no longer visible: %s. May be DNS/network change.' % ', '.join(sorted(lost)[:3]))
        elif gained:
            result = ('INFO', 'New Chrony server(s) added: %s. Verify this is expected.' % ', '.join(sorted(gained)[:3]))
    elif key == ('SECURITY','SELinux mode'):
        if 'disabled' in post_low:
            result = rules.get('disabled')
        else:
            result = rules.get('permissive')
    elif key == ('SECURITY','Auditd state'):
        # Only fire if Active state changed to stopped/failed
        # NOT for memory fluctuations (those are suppressed by _norm_auditd_state)
        if 'inactive' in post_low or 'failed' in post_low or 'stopped' in post_low:
            if 'active (running)' not in post_low:
                result = rules.get('stopped')
    elif key == ('FILESYSTEMS','CIFS/SMB mounts inventory'):
        if change_type != 'NOCHANGE':
            result = rules.get('changed')
    elif key == ('FILESYSTEMS','CIFS/SMB accessibility (ls -ltr)'):
        if change_type != 'NOCHANGE':
            if any(w in post_low for w in ('hung', 'timed out', 'unreachable', 'stale')):
                result = rules.get('hung')
            elif any(w in post_low for w in ('validated', 'accessible'))\
                    and any(w in (pre_out or '').lower() for w in ('hung', 'warn', 'crit', 'error')):
                result = rules.get('cleared')
            else:
                result = rules.get('error')
    elif key == ('FILESYSTEMS','NFS reachability'):
        if change_type != 'NOCHANGE':
            result = rules.get('fail')
    elif key == ('ISCSI','iSCSI sessions'):
        if change_type == 'MISSING_IN_POST' or 'lost' in post_low:
            result = rules.get('lost')
    elif key == ('CLUSTERING','VCS cluster summary'):
        if any(w in post_low for w in ('faulted','fault','panic')):
            result = rules.get('faulted')
        else:
            result = rules.get('changed') if 'changed' in rules else None
    elif key == ('CLUSTERING','VCS service groups state'):
        if any(w in post_low for w in ('faulted','fault')):
            result = rules.get('faulted')
    elif key == ('HARDWARE','Kernel/hardware errors today'):
        if 'mce' in post_low or 'machine check' in post_low:
            result = rules.get('mce')
        elif 'i/o error' in post_low or 'blk_update' in post_low:
            result = rules.get('io_error')
        else:
            result = rules.get('generic') or rules.get('mce')
    elif key == ('PATCHING','Last 20 installed packages'):
        if change_type == 'MISSING_IN_POST':
            result = rules.get('removed')
        else:
            result = rules.get('installed')
    elif key == ('PATCHING','Reboot required'):
        result = rules.get('required')
    elif rules:
        # Generic fallback: use 'changed' if it exists
        result = rules.get('changed') or rules.get('stopped') or rules.get('new_entry')

    # Append SME suffix for disruptive keys
    if result and key in _DISRUPTIVE:
        sev, txt = result
        result = (sev, txt + _SME_SUFFIX)

    return result


# ─────────────────────────────────────────────────────────────────────────────
# FLEET-WIDE PATTERN DETECTION
# ─────────────────────────────────────────────────────────────────────────────
def detect_fleet_patterns(server_detail_rows, total_servers, threshold_pct):
    """
    For each (section, parameter), count how many servers show any real change.
    Suppressed changes (SUPPRESSED_VOLATILE / SUPPRESSED_NOISE) are excluded —
    they are not real changes and should not trigger fleet-wide badges.
    Fleet-wide = changed on >= threshold_pct% of total_servers.
    """
    _REAL_CHANGES = frozenset(['CHANGED_STATUS','CHANGED_OUTPUT','NEW_IN_POST','MISSING_IN_POST'])
    change_counts = {}
    for row in server_detail_rows:
        if row.get('change_type','') in _REAL_CHANGES:
            key = (row.get('section',''), row.get('parameter',''))
            change_counts[key] = change_counts.get(key, set())
            change_counts[key].add(row.get('hostname',''))

    fleet_wide = set()
    if total_servers == 0:
        return fleet_wide, {}

    pattern_details = {}
    for key, hosts in change_counts.items():
        pct = (len(hosts) * 100.0) / total_servers
        if pct >= threshold_pct:
            fleet_wide.add(key)
            pattern_details[key] = {'count': len(hosts), 'pct': pct}

    return fleet_wide, pattern_details


# ─────────────────────────────────────────────────────────────────────────────
# HTML ASSETS  —  CSS + JS
# ─────────────────────────────────────────────────────────────────────────────
_CSS = u"""\
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;600&display=swap');
:root{
  --bg:#0b0d14; --bg2:#12151f; --bg3:#1a1e2e;
  --bd:#1e2335; --mid:#b0bac5; --dim:#6e7681; --tx:#e2eaf3;
  --ok:#2ecc71; --ok-bg:#0d2818; --ok-bd:#1a4d2e;
  --wa:#f5a623; --wa-bg:#2d1f00; --wa-bd:#5a3e00;
  --cr:#ff4757; --cr-bg:#2d0a08; --cr-bd:#5a1410;
  --in:#4a9eff; --in-bg:#0c1e33; --in-bd:#1a3a5c;
  --nw:#a855f7; --nw-bg:#1a1030; --nw-bd:#3d2060;
  --ms:#ff7b72; --ms-bg:#2d1010; --ms-bd:#5a2020;
  --ch:#e3b341; --ch-bg:#2d2000; --ch-bd:#5a4000;
  --tl:#00d4aa; --tl-bg:#001a15; --tl-bd:#005544;
  --ac:#f78166;
  --mono:'JetBrains Mono',monospace;
  --sans:'Inter',sans-serif;
}
*{box-sizing:border-box;margin:0;padding:0;}
body{background:var(--bg);color:var(--tx);font-family:var(--sans);font-size:14px;line-height:1.6;}
a{color:var(--in);text-decoration:none;}a:hover{text-decoration:underline;}

/* ── PAGE HEADER ── */
.page-hdr{background:var(--bg2);border-bottom:2px solid var(--bd);padding:20px 32px;
  display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;
  position:sticky;top:0;z-index:100;}
.page-title{font-size:18px;font-weight:700;letter-spacing:-.3px;}
.page-title span{color:var(--ac);}
.page-meta{font-family:var(--mono);font-size:11px;color:var(--dim);display:flex;gap:16px;flex-wrap:wrap;}
/* developer credit — top-right corner */
.dev-credit{font-family:var(--mono);font-size:10px;font-weight:700;color:var(--dim);white-space:nowrap;padding:4px 10px;border:1px solid var(--bd);border-radius:4px;background:var(--bg3);align-self:center;flex-shrink:0;letter-spacing:.03em;}
.dev-credit span{color:var(--ac);}

/* ── TAB BAR ── */
.tab-bar{display:flex;background:var(--bg2);border-bottom:1px solid var(--bd);
  padding:0 24px;gap:2px;position:sticky;top:61px;z-index:99;}
.tab{padding:12px 22px;cursor:pointer;font-size:13px;font-weight:500;color:var(--dim);
  border-bottom:2px solid transparent;transition:all .15s;white-space:nowrap;}
.tab:hover{color:var(--mid);}
.tab.active{color:var(--tx);border-bottom-color:var(--in);}
.tab-panel{display:none;}
.tab-panel.active{display:block;}

/* ── SIGN-OFF BADGE ── */
.signoff{margin:16px 32px 0;padding:12px 20px;border-radius:8px;
  display:flex;align-items:center;gap:12px;font-weight:600;font-size:14px;}
.signoff.ready {background:var(--ok-bg);border:2px solid var(--ok);color:var(--ok);}
.signoff.review{background:var(--wa-bg);border:2px solid var(--wa);color:var(--wa);}
.signoff.action{background:var(--cr-bg);border:2px solid var(--cr);color:var(--cr);}
.signoff.incomplete{background:var(--nw-bg);border:2px solid var(--nw);color:var(--nw);}
.signoff-icon{font-size:22px;}
.signoff-label{font-size:11px;font-weight:400;color:var(--mid);margin-top:2px;}

/* ── DASHBOARD CARDS ── */
.dash{display:grid;gap:1px;background:var(--bd);border-bottom:1px solid var(--bd);margin-top:0;}
.dash-row{display:contents;}
.dc{background:var(--bg2);padding:14px 20px;display:flex;flex-direction:column;gap:3px;
  cursor:pointer;transition:background .15s;border-left:3px solid transparent;}
.dc:hover{background:var(--bg3);}
.dc.active-filter{background:var(--bg3);border-left-color:var(--in);}
.dc-n{font-family:var(--mono);font-size:28px;font-weight:700;line-height:1;}
.dc-l{font-size:10px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:var(--dim);}
.dc.d-red  .dc-n{color:var(--cr);} .dc.d-amb  .dc-n{color:var(--wa);}
.dc.d-grn  .dc-n{color:var(--ok);} .dc.d-blu  .dc-n{color:var(--in);}
.dc.d-nw   .dc-n{color:var(--nw);} .dc.d-tl   .dc-n{color:var(--tl);}
.dc.d-dim  .dc-n{color:var(--dim);}

/* ── FLEET-WIDE PATTERN BOX ── */
.pattern-box{margin:16px 32px;border:1px solid var(--ch-bd);border-radius:8px;
  background:var(--ch-bg);overflow:hidden;}
.pattern-hdr{padding:10px 16px;background:rgba(210,153,34,.1);
  border-bottom:1px solid var(--ch-bd);font-size:12px;font-weight:600;
  letter-spacing:.08em;text-transform:uppercase;color:var(--ch);display:flex;align-items:center;gap:8px;}
.pattern-row{display:flex;align-items:baseline;gap:10px;padding:7px 16px;
  border-bottom:1px solid rgba(48,54,61,.4);font-size:13px;flex-wrap:wrap;}
.pattern-row:last-child{border-bottom:none;}
.pattern-sec{font-family:var(--mono);font-size:11px;color:var(--dim);}
.pattern-param{font-weight:500;color:var(--mid);flex:1;}
.pattern-pct{font-family:var(--mono);font-size:12px;color:var(--ch);}

/* ── FILTER BAR ── */
.fbar{display:flex;gap:8px;padding:10px 32px;border-bottom:1px solid var(--bd);
  background:var(--bg);flex-wrap:wrap;align-items:center;}
.flbl{font-size:11px;color:var(--dim);font-weight:500;letter-spacing:.05em;text-transform:uppercase;}
.fbtn{background:var(--bg2);border:1px solid var(--bd);color:var(--mid);
  font-family:var(--mono);font-size:11px;padding:4px 12px;border-radius:6px;
  cursor:pointer;transition:all .15s;}
.fbtn:hover{background:var(--bg3);}
.fbtn.sel{background:var(--in-bg);border-color:var(--in-bd);color:var(--in);}

/* ── MISSING FILES TABLE ── */
.missing-tbl{margin:20px 32px;border:1px solid var(--cr-bd);border-radius:8px;overflow:hidden;}
.missing-hdr{padding:10px 16px;background:rgba(255,71,87,.1);font-size:12px;font-weight:600;
  letter-spacing:.08em;text-transform:uppercase;color:var(--cr);}
.missing-row{display:grid;grid-template-columns:200px 320px 1fr;
  border-top:1px solid var(--bd);padding:8px 16px;font-size:13px;align-items:start;}
.missing-row.mhdr{background:var(--bg3);font-size:11px;font-weight:600;
  color:var(--dim);font-family:var(--mono);letter-spacing:.06em;text-transform:uppercase;}
.missing-host{font-family:var(--mono);font-size:12px;color:var(--cr);}
.missing-file{font-family:var(--mono);font-size:11px;color:var(--dim);}
.missing-note{font-size:12px;color:var(--mid);}

/* ── SERVER CARDS ── */
.main{padding:0 32px 48px;}
.srv-card{margin-top:12px;border:1px solid var(--bd);border-radius:8px;
  overflow:hidden;transition:border-color .15s;}
.srv-card.rag-red  {border-left:4px solid var(--cr);}
.srv-card.rag-amb  {border-left:4px solid var(--wa);}
.srv-card.rag-grn  {border-left:4px solid var(--ok);}
.srv-card.rag-inc  {border-left:4px solid var(--nw);}
.srv-card.hidden   {display:none;}
.srv-hdr{background:var(--bg2);padding:10px 16px;display:flex;align-items:center;
  gap:12px;cursor:pointer;flex-wrap:wrap;}
.srv-hdr:hover{background:var(--bg3);}
.srv-name{font-family:var(--mono);font-size:14px;font-weight:600;color:var(--tx);}
.srv-meta{font-family:var(--mono);font-size:11px;color:var(--dim);display:flex;gap:10px;flex-wrap:wrap;}
.srv-counts{display:flex;gap:6px;margin-left:auto;flex-wrap:wrap;align-items:center;}
.srv-body{display:none;border-top:1px solid var(--bd);}
.srv-body.open{display:block;}
.chev{font-size:10px;color:var(--dim);transition:transform .2s;flex-shrink:0;}
.srv-hdr.open .chev{transform:rotate(180deg);}

/* ── RAG DOT ── */
.rag-dot{width:10px;height:10px;border-radius:50%;display:inline-block;flex-shrink:0;}
.rag-dot.red{background:var(--cr);box-shadow:0 0 6px var(--cr);}
.rag-dot.amb{background:var(--wa);box-shadow:0 0 6px var(--wa);}
.rag-dot.grn{background:var(--ok);box-shadow:0 0 6px var(--ok);}
.rag-dot.inc{background:var(--nw);box-shadow:0 0 4px var(--nw);}

/* ── STATUS / CHANGE PILLS ── */
.pill{font-family:var(--mono);font-size:10px;font-weight:600;padding:2px 7px;
  border-radius:4px;letter-spacing:.04em;white-space:nowrap;flex-shrink:0;}
.po{background:var(--ok-bg);border:1px solid var(--ok-bd);color:var(--ok);}
.pw{background:var(--wa-bg);border:1px solid var(--wa-bd);color:var(--wa);}
.pc{background:var(--cr-bg);border:1px solid var(--cr-bd);color:var(--cr);}
.pi{background:var(--in-bg);border:1px solid var(--in-bd);color:var(--in);}
.pn{background:var(--nw-bg);border:1px solid var(--nw-bd);color:var(--nw);}
.pm{background:var(--ms-bg);border:1px solid var(--ms-bd);color:var(--ms);}
.pg{background:var(--ch-bg);border:1px solid var(--ch-bd);color:var(--ch);}
.pq{background:var(--bg3);border:1px solid var(--bd);color:var(--dim);}
.ptl{background:var(--tl-bg);border:1px solid var(--tl-bd);color:var(--tl);}

/* ── CHECK ROWS — PRE/POST ── */
.checks-table{width:100%;}
.chk-sec-hdr{background:var(--bg3);padding:7px 16px;font-family:var(--mono);
  font-size:10px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;
  color:var(--dim);border-bottom:1px solid var(--bd);}
.chk-row{display:grid;grid-template-columns:32px 200px 80px 1fr;
  border-bottom:1px solid var(--bd);background:var(--bg2);transition:background .1s;}
.chk-row:hover{background:var(--bg3);}
.chk-row.brc{border-left:3px solid var(--cr);}
.chk-row.brw{border-left:3px solid var(--wa);}
.chk-row.bro{border-left:3px solid var(--ok);}
.chk-row.bri{border-left:3px solid transparent;}
.chk-row.hidden{display:none;}
.chk-hdr-row{display:grid;grid-template-columns:32px 200px 80px 1fr;
  background:var(--bg3);border-bottom:2px solid var(--bd);}
.chk-hdr-row .cc{font-family:var(--mono);font-size:10px;font-weight:700;
  letter-spacing:.09em;text-transform:uppercase;color:var(--dim);padding:8px 12px;}
.cc{padding:10px 14px;font-size:13px;border-right:1px solid var(--bd);
  display:flex;align-items:flex-start;word-break:break-word;}
.cc:last-child{border-right:none;}
.cc-num{color:var(--dim);font-family:var(--mono);font-size:11px;justify-content:center;}
.cc-sec{font-family:var(--mono);font-size:11px;color:var(--dim);}
.cc-param{font-size:13px;font-weight:600;color:var(--tx);}
.cc-out{font-family:var(--mono);font-size:12px;color:var(--mid);
  white-space:pre-wrap;word-break:break-word;max-height:80px;overflow:hidden;
  position:relative;transition:max-height .3s;}
.cc-out.exp{max-height:2000px;}
.cc-out.clip::after{content:'';position:absolute;bottom:0;left:0;right:0;height:24px;
  background:linear-gradient(transparent,var(--bg2));pointer-events:none;}
.chk-row:hover .cc-out.clip::after{background:linear-gradient(transparent,var(--bg3));}
.cc-out.warn-out{font-weight:600;color:#ffe57a;background:rgba(255,200,0,.07);
  border:1px solid rgba(255,180,0,.2);border-radius:4px;padding:3px 6px;}
.xbtn{background:none;border:1px solid var(--bd);color:var(--dim);
  font-family:var(--mono);font-size:10px;padding:2px 6px;border-radius:4px;
  cursor:pointer;margin-top:3px;transition:all .15s;display:inline-block;}
.xbtn:hover{border-color:var(--in);color:var(--in);}

/* ── CHECK ROWS — COMPARE ── */
.cmp-row{display:grid;grid-template-columns:20px 110px 200px 120px 1fr 1fr;
  border-bottom:1px solid var(--bd);background:var(--bg2);transition:background .1s;}
.cmp-row:hover{background:var(--bg3);}
.cmp-row.bcs{border-left:3px solid var(--wa);}
.cmp-row.bco{border-left:3px solid var(--in);}
.cmp-row.bcn{border-left:3px solid var(--nw);}
.cmp-row.bcm{border-left:3px solid var(--ms);}
.cmp-row.bcq{border-left:3px solid transparent;}
.cmp-row.hidden{display:none;}
.cmp-hdr-row{display:grid;grid-template-columns:20px 110px 200px 120px 1fr 1fr;
  background:var(--bg3);border-bottom:1px solid var(--bd);}
.cmp-hdr-row .cc{font-family:var(--mono);font-size:10px;font-weight:600;
  letter-spacing:.07em;text-transform:uppercase;color:var(--dim);}
.diff-cell{padding:6px 10px;font-family:var(--mono);font-size:11px;
  white-space:pre-wrap;word-break:break-word;max-height:100px;overflow:hidden;position:relative;}
.diff-pre {background:#1a0f0f;border:1px solid var(--cr-bd);color:#ff9a94;border-radius:4px;}
.diff-post{background:#0a1a0a;border:1px solid var(--ok-bd);color:#7ee787;border-radius:4px;}
.diff-cell.exp{max-height:2000px;}
.diff-cell.clip::after{content:'';position:absolute;bottom:0;left:0;right:0;height:24px;pointer-events:none;}
.diff-pre.clip::after {background:linear-gradient(transparent,#1a0f0f);}
.diff-post.clip::after{background:linear-gradient(transparent,#0a1a0a);}
mark.removed{background:#7a0e0e;color:#ffe8e6;padding:2px 5px;border-radius:3px;
  font-weight:700;border:1px solid #ff3333;text-decoration:line-through;}
mark.added  {background:#0a4a18;color:#d0ffe0;padding:2px 5px;border-radius:3px;
  font-weight:700;border:1px solid #22ee55;}

/* ── ADVICE ── */
.advice{margin:6px 0 0;padding:7px 11px;border-radius:5px;font-size:12px;
  line-height:1.55;border-left:3px solid;}
.adv-crit{background:#2d0a08;border-color:#f85149;color:#ffa0a0;}
.adv-warn{background:#2d1f00;border-color:#d29922;color:#f0c060;}
.adv-info{background:#0c1e33;border-color:#58a6ff;color:#90c8ff;}
.adv-hdr{font-weight:700;font-size:10px;letter-spacing:.06em;text-transform:uppercase;margin-bottom:2px;}
.sme-warn{display:block;margin-top:7px;padding:6px 10px;background:rgba(255,140,0,.14);
  border:2px solid #ff8c00;border-radius:5px;color:#ffcc55;font-weight:700;font-size:11.5px;}
.fleet-badge{font-family:var(--mono);font-size:9px;font-weight:600;padding:1px 5px;
  border-radius:3px;background:var(--ch-bg);border:1px solid var(--ch-bd);color:var(--ch);}

/* ── FOOTER ── */
.foot{border-top:1px solid var(--bd);padding:14px 32px;font-family:var(--mono);
  font-size:11px;color:var(--dim);display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;}
.na{font-family:var(--mono);font-size:11px;color:var(--dim);font-style:italic;}

/* ── EMPTY FILTER STATE MESSAGE ── */
.filter-empty-msg{padding:14px 20px;font-family:var(--mono);font-size:12px;
  color:var(--dim);font-style:italic;border-top:1px solid var(--bd);
  display:flex;align-items:center;gap:8px;}

/* ── DOWNLOAD BUTTON — single floating corner button ── */
.dl-fab{position:fixed;bottom:28px;right:28px;z-index:200;display:flex;flex-direction:column;
  align-items:flex-end;gap:8px;}
.dl-fab-main{display:inline-flex;align-items:center;gap:8px;padding:9px 18px;
  border-radius:10px;font-size:13px;font-weight:600;cursor:pointer;
  border:1px solid;transition:all .18s;white-space:nowrap;font-family:var(--sans);
  background:var(--bg3);border-color:var(--bd);color:var(--tx);
  box-shadow:0 4px 20px rgba(0,0,0,.6);}
.dl-fab-main:hover{background:var(--bg2);border-color:var(--in);color:var(--in);}
.dl-fab-menu{display:none;flex-direction:column;gap:6px;align-items:flex-end;}
.dl-fab-menu.open{display:flex;}
.dl-fab-item{display:inline-flex;align-items:center;gap:7px;padding:7px 16px;
  border-radius:8px;font-size:12px;font-weight:600;cursor:pointer;
  border:1px solid;transition:all .15s;white-space:nowrap;font-family:var(--sans);
  box-shadow:0 2px 12px rgba(0,0,0,.5);}
.dl-fab-item:hover{filter:brightness(1.2);}
.dl-fab-item.csv{background:var(--tl-bg);border-color:var(--tl-bd);color:var(--tl);}
.dl-fab-item.xlsx{background:#1a2a12;border-color:#3a6020;color:#7ec850;}
.dl-spinner{display:none;width:12px;height:12px;border:2px solid currentColor;
  border-top-color:transparent;border-radius:50%;animation:spin .6s linear infinite;}
@keyframes spin{to{transform:rotate(360deg);}}
.dl-toast{position:fixed;bottom:80px;right:28px;z-index:9999;
  padding:10px 18px;border-radius:8px;font-size:13px;font-weight:500;
  background:var(--bg3);border:1px solid var(--bd);color:var(--tx);
  box-shadow:0 4px 20px rgba(0,0,0,.5);opacity:0;
  transition:opacity .25s;pointer-events:none;}
.dl-toast.show{opacity:1;}
"""

_JS = u"""\
// ── UID counter for expand/collapse
var _uid=0;function nextUid(){return 'e'+(++_uid);}

// ── Expand/collapse output cell
function xp(id,btn){
  var el=document.getElementById(id);if(!el)return;
  var exp=el.className.indexOf('exp')>=0;
  if(exp){el.className=el.className.replace(/\\bexp\\b/,'clip');if(btn)btn.innerHTML='&#9660; expand';}
  else   {el.className=el.className.replace(/\\bclip\\b/,'exp');if(btn)btn.innerHTML='&#9650; collapse';}
}

// ── Tab switching
function showTab(tid){
  var panels=document.querySelectorAll('.tab-panel');
  for(var i=0;i<panels.length;i++){panels[i].className=panels[i].className.replace(/\\bactive\\b/,'').trim();}
  var tabs=document.querySelectorAll('.tab');
  for(var i=0;i<tabs.length;i++){tabs[i].className=tabs[i].className.replace(/\\bactive\\b/,'').trim();}
  var p=document.getElementById('panel-'+tid);if(p)p.className+=' active';
  var t=document.getElementById('tab-'+tid);if(t) t.className+=' active';
}

// ── Dashboard card click → filter servers
function dashFilter(panelId, filterKey, filterVal, cardEl){
  // Highlight clicked card
  var cards=document.querySelectorAll('#'+panelId+' .dc');
  for(var i=0;i<cards.length;i++){
    cards[i].className=cards[i].className.replace(/\\bactive-filter\\b/,'').trim();
  }
  if(cardEl){cardEl.className+=' active-filter';}

  // Map dashboard filterKey → the row-level filterRows mode to apply inside each card
  // For compare mode: when a change-type tile is clicked, auto-filter rows inside cards
  var rowFilter=null;
  if(filterKey==='HAS_CHANGED_STATUS'){rowFilter='CHANGED_STATUS';}
  else if(filterKey==='HAS_CHANGED_OUTPUT'){rowFilter='CHANGED';}
  else if(filterKey==='HAS_NEW_MISSING'){rowFilter='NEW_MISSING';}
  else if(filterKey==='ALL'||(filterKey==='RAG'&&filterVal==='GREEN')){rowFilter='ALL';}
  else if(filterKey==='RAG'){rowFilter='CHANGED';}

  var srvCards=document.querySelectorAll('#'+panelId+' .srv-card');
  for(var i=0;i<srvCards.length;i++){
    var c=srvCards[i];
    var rag=c.getAttribute('data-rag')||'';
    var show=false;
    if(filterKey==='ALL'){
      show=true;
    } else if(filterKey==='RAG'){
      show=(rag===filterVal);
    } else if(filterKey==='RAG_RED_AMB'){
      show=(rag==='RED'||rag==='AMBER');
    } else if(filterKey==='HAS_CRIT'){
      show=c.getAttribute('data-has-crit')==='1';
    } else if(filterKey==='HAS_WARN'){
      show=c.getAttribute('data-has-warn')==='1';
    } else if(filterKey==='HAS_CHANGED_STATUS'){
      show=c.getAttribute('data-has-cs')==='1';
    } else if(filterKey==='HAS_CHANGED_OUTPUT'){
      show=c.getAttribute('data-has-co')==='1';
    } else if(filterKey==='HAS_NEW_MISSING'){
      show=c.getAttribute('data-has-nm')==='1';
    }
    if(show){c.className=c.className.replace(/\\bhidden\\b/,'').trim();}
    else if(c.className.indexOf('hidden')<0){c.className+=' hidden';}
    // Auto-expand non-green servers when filtered (except ALL and GREEN)
    if(show && filterKey!=='ALL' && filterKey!=='RAG' && filterVal!=='GREEN'){
      var body=c.querySelector('.srv-body');
      var hdr=c.querySelector('.srv-hdr');
      if(body&&body.className.indexOf('open')<0){
        body.className+=' open';
        if(hdr) hdr.className+=' open';
      }
    }
    // Apply row-level filter inside each visible card (compare mode)
    if(show && rowFilter!==null){
      var tableId=c.querySelector('.checks-table');
      if(tableId&&tableId.id){
        _applyRowFilter(tableId.id, rowFilter);
        // Sync the inner filter buttons too
        _syncFbtns(tableId.id, rowFilter);
      }
    }
  }
  // Show/hide missing table
  var mt=document.getElementById(panelId+'-missing-tbl');
  if(mt){
    if(filterKey==='MISSING'||(filterKey==='RAG'&&filterVal==='INCOMPLETE')){
      mt.style.display='';
    } else {
      mt.style.display='none';
    }
  }
  // Hide srv-cards section when showing missing table only
  var sc=document.getElementById(panelId+'-srv-section');
  if(sc){
    if(filterKey==='MISSING'||(filterKey==='RAG'&&filterVal==='INCOMPLETE')){
      sc.style.display='none';
    } else {
      sc.style.display='';
    }
  }
}

// ── Toggle server card expand/collapse
function toggleSrv(hdrEl){
  var body=hdrEl.nextElementSibling;if(!body)return;
  var open=body.className.indexOf('open')>=0;
  if(open){
    body.className=body.className.replace(/\\bopen\\b/,'').trim();
    hdrEl.className=hdrEl.className.replace(/\\bopen\\b/,'').trim();
  } else {
    body.className+=' open';
    hdrEl.className+=' open';
    // Apply CHANGED filter on first open (matching v5 default behaviour)
    var tbl=body.querySelector('.checks-table');
    if(tbl&&!tbl.getAttribute('data-filtered')){
      tbl.setAttribute('data-filtered','1');
      _applyRowFilter(tbl.id,'CHANGED');
    }
  }
}

// ── Core row-filter logic (shared by filterRows and dashFilter)
function _applyRowFilter(containerId, ch){
  var rows=document.querySelectorAll('#'+containerId+' .cmp-row');
  for(var i=0;i<rows.length;i++){
    var r=rows[i];
    var ct=r.getAttribute('data-ct')||'NOCHANGE';
    var realChange=(ct==='CHANGED_STATUS'||ct==='CHANGED_OUTPUT'||ct==='NEW_IN_POST'||ct==='MISSING_IN_POST');
    var show=false;
    if(ch==='ALL'){show=true;}
    else if(ch==='CHANGED'){show=realChange;}
    else if(ch==='CHANGED_STATUS'){show=(ct==='CHANGED_STATUS');}
    else if(ch==='CHANGED_OUTPUT'){show=(ct==='CHANGED_OUTPUT');}
    else if(ch==='NEW_MISSING'){show=(ct==='NEW_IN_POST'||ct==='MISSING_IN_POST');}
    else if(ch==='NOCHANGE'){show=(!realChange);}
    else{show=(ct===ch);}
    if(show){r.className=r.className.replace(/\\bhidden\\b/,'').trim();}
    else if(r.className.indexOf('hidden')<0){r.className+=' hidden';}
  }
}

// ── Sync filter button highlights to match applied filter
function _syncFbtns(containerId, ch){
  var btns=document.querySelectorAll('#'+containerId+' .fbtn');
  for(var i=0;i<btns.length;i++){
    var b=btns[i];
    var bc=b.getAttribute('data-filter')||'';
    if(bc===ch){b.className=b.className.indexOf('sel')<0?b.className+' sel':b.className;}
    else{b.className=b.className.replace(/\\bsel\\b/,'').trim();}
  }
}

// ── Filter check rows inside a server card (compare mode)
function filterRows(containerId,ch,btn){
  _applyRowFilter(containerId, ch);
  // Update button highlight state
  var btns=document.querySelectorAll('#'+containerId+' .fbtn');
  for(var i=0;i<btns.length;i++){
    btns[i].className=btns[i].className.replace(/\\bsel\\b/,'').trim();
  }
  if(btn){btn.className+=' sel';}
}

// ── On load: default tabs active; apply CHANGED filter to all compare cards ──
window.addEventListener('DOMContentLoaded',function(){
  var firstTab=document.querySelector('.tab');
  if(firstTab&&firstTab.className.indexOf('active')<0){firstTab.className+=' active';}
  var firstPanel=document.querySelector('.tab-panel');
  if(firstPanel&&firstPanel.className.indexOf('active')<0){firstPanel.className+=' active';}
  // Apply CHANGED filter to every compare card's row table (matches v5 default)
  var tbls=document.querySelectorAll('.checks-table');
  for(var i=0;i<tbls.length;i++){
    var tbl=tbls[i];
    if(tbl.id){tbl.setAttribute('data-filtered','1');_applyRowFilter(tbl.id,'CHANGED');}
  }
});

// ── Download FAB: toggle menu open/close
function dlFabToggle(){
  var menu=document.getElementById('dl-fab-menu');
  if(menu){menu.className=menu.className.indexOf('open')>=0?
    menu.className.replace(/\\bopen\\b/,'').trim():menu.className+' open';}
}
// Close FAB menu when clicking elsewhere
document.addEventListener('click',function(e){
  var fab=document.getElementById('dl-fab');
  if(fab&&!fab.contains(e.target)){
    var menu=document.getElementById('dl-fab-menu');
    if(menu){menu.className=menu.className.replace(/\\bopen\\b/,'').trim();}
  }
});

// ═══════════════════════════════════════════════════════════════
// DOWNLOAD ENGINE  — pure JS, zero external dependencies
// Supports: CSV download  +  XLSX (OpenXML) download
// ═══════════════════════════════════════════════════════════════

// ── Toast notification
function _dlToast(msg,ok){
  var t=document.getElementById('dl-toast');
  if(!t){t=document.createElement('div');t.id='dl-toast';t.className='dl-toast';document.body.appendChild(t);}
  t.textContent=msg;
  t.style.borderColor=ok?'var(--ok-bd)':'var(--cr-bd)';
  t.style.color=ok?'var(--ok)':'var(--cr)';
  t.className='dl-toast show';
  clearTimeout(t._tid);
  t._tid=setTimeout(function(){t.className='dl-toast';},3200);
}

// ── Spinner toggle
function _dlSpin(btnEl,on){
  if(!btnEl)return;
  var sp=btnEl.querySelector('.dl-spinner');
  if(sp)sp.style.display=on?'inline-block':'none';
  btnEl.disabled=on;
}

// ── Trigger browser download from a Blob or data-URI
function _dlTrigger(blob,filename){
  var url=URL.createObjectURL(blob);
  var a=document.createElement('a');
  a.href=url;a.download=filename;
  document.body.appendChild(a);a.click();
  setTimeout(function(){URL.revokeObjectURL(url);document.body.removeChild(a);},1000);
}

// ── Escape a value for CSV
function _csvCell(v){
  var s=String(v==null?'':v);
  if(s.indexOf(',')>=0||s.indexOf('"')>=0||s.indexOf('\\n')>=0||s.indexOf('\\r')>=0){
    return '"'+s.replace(/"/g,'""')+'"';
  }
  return s;
}

// ── Build and download a CSV from a rows array
function dlCSV(dataKey,filename,btnEl){
  _dlSpin(btnEl,true);
  setTimeout(function(){
    try{
      var ds=window._dlData&&window._dlData[dataKey];
      if(!ds||!ds.rows||!ds.rows.length){_dlToast('No data to export','error');_dlSpin(btnEl,false);return;}
      var lines=[ds.headers.map(_csvCell).join(',')];
      for(var i=0;i<ds.rows.length;i++){
        lines.push(ds.rows[i].map(_csvCell).join(','));
      }
      var blob=new Blob([lines.join('\\r\\n')],{type:'text/csv;charset=utf-8;'});
      _dlTrigger(blob,filename);
      _dlToast('\\u2713  CSV downloaded: '+filename,true);
    }catch(e){_dlToast('Export failed: '+e.message,false);}
    _dlSpin(btnEl,false);
  },30);
}

// ── Minimal pure-JS XLSX writer (OpenXML / SpreadsheetML, no dependencies)
// Produces a valid .xlsx that opens in Excel, LibreOffice, Google Sheets.
// Supports: string/number cells, bold header row, per-column widths,
//           frozen top row (split pane), auto-filter, RAG row colouring.
(function(){
  // XML helpers
  function esc(s){
    return String(s==null?'':s)
      .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
      .replace(/"/g,'&quot;').replace(/'/g,'&#39;');
  }
  function colName(n){  // 0-indexed → A, B, ..., Z, AA, ...
    var s='';n++;
    while(n>0){var r=(n-1)%26;s=String.fromCharCode(65+r)+s;n=Math.floor((n-1)/26);}
    return s;
  }

  // RAG colour fills (ARGB hex)
  var _RAG_FILL={
    'RED':    'FFFFE0E0',
    'AMBER':  'FFFFF3CD',
    'GREEN':  'FFE6FFE6',
    'INCOMPLETE': 'FFF3E6FF',
    'CRIT':   'FFFFE0E0',
    'WARN':   'FFFFF3CD',
    'OK':     'FFE6FFE6',
    'INFO':   'FFE6F0FF',
    'CHANGED_STATUS':  'FFFFF3CD',
    'CHANGED_OUTPUT':  'FFE6F0FF',
    'NEW_IN_POST':     'FFECF5FF',
    'MISSING_IN_POST': 'FFFFE8E8',
    'NOCHANGE':        null,
    'SUPPRESSED_VOLATILE': 'FFF0F0F0',
    'SUPPRESSED_NOISE':    'FFF5F5FF',
  };

  function buildXLSX(ds,filename){
    var headers=ds.headers;
    var rows=ds.rows;
    var ragCol=ds.ragCol!=null?ds.ragCol:-1;    // column index carrying RAG/status value
    var colWidths=ds.colWidths||[];

    // ── Shared strings (deduplicated string table)
    var strMap={};var strArr=[];
    function si(v){
      var s=String(v==null?'':v);
      if(!(s in strMap)){strMap[s]=strArr.length;strArr.push(s);}
      return strMap[s];
    }

    // ── Styles: we need fills for RAG colours + fonts
    // styleId 0 = normal, 1 = bold header, 2..N = RAG fills
    var fillKeys=Object.keys(_RAG_FILL).filter(function(k){return _RAG_FILL[k];});
    var fillIdMap={};  // ragValue → fillId (2-based, 0=none,1=grey reserved)
    var fills=['<fill><patternFill patternType="none"/></fill>',
               '<fill><patternFill patternType="gray125"/></fill>'];
    for(var fi=0;fi<fillKeys.length;fi++){
      fillIdMap[fillKeys[fi]]=fills.length;
      fills.push('<fill><patternFill patternType="solid"><fgColor rgb="'+_RAG_FILL[fillKeys[fi]]+'"/></patternFill></fill>');
    }

    // xf (cell formats):
    //   xfId 0 = default
    //   xfId 1 = bold (header)
    //   xfId 2..N = fill per RAG value
    var xfs=['<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>',
             '<xf numFmtId="0" fontId="1" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1"/>'];
    var ragXfMap={};
    for(var ri=0;ri<fillKeys.length;ri++){
      ragXfMap[fillKeys[ri]]=xfs.length;
      xfs.push('<xf numFmtId="0" fontId="0" fillId="'+fillIdMap[fillKeys[ri]]+'" borderId="0" xfId="0" applyFill="1"/>');
    }

    var stylesXml='<?xml version="1.0" encoding="UTF-8"?>'+
      '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'+
      '<fonts count="2">'+
        '<font><sz val="10"/><name val="Calibri"/></font>'+
        '<font><b/><sz val="10"/><name val="Calibri"/></font>'+
      '</fonts>'+
      '<fills count="'+fills.length+'">'+fills.join('')+'</fills>'+
      '<borders count="2">'+
        '<border><left/><right/><top/><bottom/><diagonal/></border>'+
        '<border><left style="thin"><color rgb="FFB0B0B0"/></left>'+
          '<right style="thin"><color rgb="FFB0B0B0"/></right>'+
          '<top style="thin"><color rgb="FFB0B0B0"/></top>'+
          '<bottom style="thin"><color rgb="FFB0B0B0"/></bottom>'+
          '<diagonal/></border>'+
      '</borders>'+
      '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'+
      '<cellXfs count="'+xfs.length+'">'+xfs.join('')+'</cellXfs>'+
      '</styleSheet>';

    // ── Sheet XML
    var maxCol=headers.length-1;
    var sheetRows=[];

    // Header row
    var hdrCells=[];
    for(var c=0;c<headers.length;c++){
      var addr=colName(c)+'1';
      hdrCells.push('<c r="'+addr+'" t="s" s="1"><v>'+si(headers[c])+'</v></c>');
    }
    sheetRows.push('<row r="1">'+hdrCells.join('')+'</row>');

    // Data rows
    for(var r=0;r<rows.length;r++){
      var rowNum=r+2;
      var ragVal=ragCol>=0?(rows[r][ragCol]||''):'';
      var xfId=ragXfMap[ragVal]||0;
      var cells=[];
      for(var c=0;c<headers.length;c++){
        var addr=colName(c)+rowNum;
        var v=rows[r][c];
        var cellXf=xfId;
        // If this specific cell has its own RAG override (e.g. status column)
        if(c===ragCol&&ragXfMap[v]){cellXf=ragXfMap[v];}
        var sAttr=cellXf?' s="'+cellXf+'"':'';
        if(v==null||v===''){
          cells.push('<c r="'+addr+'"'+sAttr+'/>');
        } else if(/^-?\d+(\.\d+)?$/.test(String(v))){
          // Strict integer/decimal numeric check — avoids JS isNaN edge cases
          // where whitespace, "Infinity", "1e5", "0x1A" etc. pass isNaN falsely
          cells.push('<c r="'+addr+'"'+sAttr+'><v>'+esc(v)+'</v></c>');
        } else {
          cells.push('<c r="'+addr+'" t="s"'+sAttr+'><v>'+si(v)+'</v></c>');
        }
      }
      sheetRows.push('<row r="'+rowNum+'">'+cells.join('')+'</row>');
    }

    // Column widths
    var colDefs='';
    if(colWidths.length){
      var cwParts=['<cols>'];
      for(var ci=0;ci<colWidths.length;ci++){
        if(colWidths[ci]){
          cwParts.push('<col min="'+(ci+1)+'" max="'+(ci+1)+'" width="'+colWidths[ci]+'" customWidth="1"/>');
        }
      }
      cwParts.push('</cols>');
      colDefs=cwParts.join('');
    }

    // Freeze top row (split pane after row 1)
    var freezePane='<sheetViews><sheetView workbookViewId="0">'+
      '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'+
      '</sheetView></sheetViews>';

    // Auto-filter on header row
    var lastAddr=colName(maxCol)+'1';
    var autoFilter='<autoFilter ref="A1:'+lastAddr+'"/>';

    var sheetXml='<?xml version="1.0" encoding="UTF-8"?>'+
      '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'+
      freezePane+colDefs+
      '<sheetData>'+sheetRows.join('')+'</sheetData>'+
      autoFilter+
      '</worksheet>';

    // ── Shared strings XML
    var ssXml='<?xml version="1.0" encoding="UTF-8"?>'+
      '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'+
      ' count="'+strArr.length+'" uniqueCount="'+strArr.length+'">'+
      strArr.map(function(s){return '<si><t xml:space="preserve">'+esc(s)+'</t></si>';}).join('')+
      '</sst>';

    // ── Workbook XML
    var wbXml='<?xml version="1.0" encoding="UTF-8"?>'+
      '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'+
      ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'+
      '<sheets><sheet name="'+esc(ds.sheetName||'Data')+'" sheetId="1" r:id="rId1"/></sheets>'+
      '</workbook>';

    // ── Relationship files
    var wbRels='<?xml version="1.0" encoding="UTF-8"?>'+
      '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'+
      '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'+
      '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'+
      '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'+
      '</Relationships>';

    var topRels='<?xml version="1.0" encoding="UTF-8"?>'+
      '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'+
      '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'+
      '</Relationships>';

    var ct='<?xml version="1.0" encoding="UTF-8"?>'+
      '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'+
      '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'+
      '<Default Extension="xml" ContentType="application/xml"/>'+
      '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'+
      '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'+
      '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'+
      '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'+
      '</Types>';

    // ── ZIP assembly using JSZip-free approach: build raw ZIP in ArrayBuffer
    return _buildZip([
      {name:'[Content_Types].xml',    data:ct},
      {name:'_rels/.rels',            data:topRels},
      {name:'xl/workbook.xml',        data:wbXml},
      {name:'xl/_rels/workbook.xml.rels', data:wbRels},
      {name:'xl/worksheets/sheet1.xml',  data:sheetXml},
      {name:'xl/sharedStrings.xml',   data:ssXml},
      {name:'xl/styles.xml',          data:stylesXml},
    ]);
  }

  // ── Minimal ZIP writer (DEFLATE-store, no compression — valid ZIP/XLSX)
  function _str2bytes(s){
    var b=new Uint8Array(s.length);
    for(var i=0;i<s.length;i++)b[i]=s.charCodeAt(i)&0xff;
    return b;
  }
  function _utf8bytes(s){
    return new TextEncoder().encode(s);
  }
  function _crc32(buf){
    var crc=0xFFFFFFFF;
    var table=_crc32.t;
    if(!table){
      table=new Uint32Array(256);
      for(var n=0;n<256;n++){
        var c=n;
        for(var k=0;k<8;k++)c=c&1?(0xEDB88320^(c>>>1)):(c>>>1);
        table[n]=c;
      }
      _crc32.t=table;
    }
    for(var i=0;i<buf.length;i++)crc=table[(crc^buf[i])&0xff]^(crc>>>8);
    return (crc^0xFFFFFFFF)>>>0;
  }
  function _le16(n){return [n&0xff,(n>>8)&0xff];}
  function _le32(n){return [n&0xff,(n>>8)&0xff,(n>>16)&0xff,(n>>24)&0xff];}
  function _concat(arrays){
    var total=0;
    for(var i=0;i<arrays.length;i++)total+=arrays[i].length;
    var out=new Uint8Array(total);var off=0;
    for(var i=0;i<arrays.length;i++){out.set(arrays[i],off);off+=arrays[i].length;}
    return out;
  }

  function _buildZip(files){
    var localHeaders=[];var centralDirs=[];var offset=0;
    for(var i=0;i<files.length;i++){
      var name=files[i].name;
      var data=_utf8bytes(files[i].data);
      var nameBytes=_utf8bytes(name);
      var crc=_crc32(data);
      var dosTime=0x0000,dosDate=0x5261; // fixed timestamp
      // Local file header
      var lh=new Uint8Array([
        0x50,0x4b,0x03,0x04,  // signature
        0x14,0x00,             // version needed
        0x00,0x00,             // flags (none — no data descriptor, no special encoding)
        0x00,0x00,             // compression (store)
      ].concat(_le16(dosTime),_le16(dosDate),_le32(crc),
               _le32(data.length),_le32(data.length),
               _le16(nameBytes.length),[0x00,0x00]));
      var localEntry=_concat([lh,nameBytes,data]);
      localHeaders.push(localEntry);
      // Central directory entry — must be exactly 46 bytes fixed header
      // Fields: sig(4)+ver_made(2)+ver_need(2)+flags(2)+comp(2)+time(2)+date(2)
      //        +crc(4)+comp_sz(4)+uncomp_sz(4)+name_len(2)+extra_len(2)
      //        +comment_len(2)+disk_start(2)+int_attr(2)+ext_attr(4)+lh_offset(4) = 46
      var cd=new Uint8Array([\
        0x50,0x4b,0x01,0x02,  // signature
        0x3f,0x00,             // version made by (63 = spec 6.3)
        0x14,0x00,             // version needed (20 = 2.0)
        0x00,0x00,             // flags (none)
        0x00,0x00,             // compression (store)
      ].concat(_le16(dosTime),_le16(dosDate),_le32(crc),
               _le32(data.length),_le32(data.length),
               _le16(nameBytes.length),
               [0x00,0x00,   // extra field length = 0
                0x00,0x00,   // file comment length = 0
                0x00,0x00,   // disk number start = 0
                0x00,0x00,   // internal file attributes = 0
                0x00,0x00,0x00,0x00],  // external file attributes = 0 (MUST be 4 bytes)
               _le32(offset)));
      centralDirs.push(_concat([cd,nameBytes]));
      offset+=localEntry.length;
    }
    var cdStart=offset;
    var cdSize=0;for(var i=0;i<centralDirs.length;i++)cdSize+=centralDirs[i].length;
    var eocd=new Uint8Array([
      0x50,0x4b,0x05,0x06,0x00,0x00,0x00,0x00,
    ].concat(_le16(files.length),_le16(files.length),
             _le32(cdSize),_le32(cdStart),[0x00,0x00]));
    return _concat(localHeaders.concat(centralDirs).concat([eocd]));
  }

  // ── Public entry point
  window.dlXLSX=function(dataKey,filename,btnEl){
    _dlSpin(btnEl,true);
    setTimeout(function(){
      try{
        var ds=window._dlData&&window._dlData[dataKey];
        if(!ds||!ds.rows||!ds.rows.length){_dlToast('No data to export','error');_dlSpin(btnEl,false);return;}
        var zipBytes=buildXLSX(ds,filename);
        var blob=new Blob([zipBytes],{type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'});
        _dlTrigger(blob,filename);
        _dlToast('\\u2713  Excel downloaded: '+filename,true);
      }catch(e){_dlToast('Export failed: '+e.message,false);console.error(e);}
      _dlSpin(btnEl,false);
    },30);
  };
})();
"""


# ─────────────────────────────────────────────────────────────────────────────
# HTML HELPERS
# ─────────────────────────────────────────────────────────────────────────────
_UID_CTR = [0]

def _uid():
    _UID_CTR[0] += 1
    return 'e%d' % _UID_CTR[0]


_STATUS_PILL = {
    'OK':   u'<span class="pill po">OK</span>',
    'WARN': u'<span class="pill pw">WARN</span>',
    'CRIT': u'<span class="pill pc">CRIT</span>',
    'INFO': u'<span class="pill pi">INFO</span>',
}
_CHANGE_PILL = {
    'NOCHANGE':           u'<span class="pill pq">NO&#8209;CHANGE</span>',
    'CHANGED_STATUS':     u'<span class="pill pg">STATUS&#8209;CHANGED</span>',
    'CHANGED_OUTPUT':     u'<span class="pill pi">OUTPUT&#8209;CHANGED</span>',
    'NEW_IN_POST':        u'<span class="pill pn">NEW&#8209;IN&#8209;POST</span>',
    'MISSING_IN_POST':    u'<span class="pill pm">MISSING&#8209;IN&#8209;POST</span>',
    'SUPPRESSED_VOLATILE':u'<span class="pill pq">NO&#8209;CHANGE</span>',
    'SUPPRESSED_NOISE':   u'<span class="pill pq">NO&#8209;CHANGE</span>',
}
_STATUS_BDR = {'CRIT':'brc','WARN':'brw','OK':'bro','INFO':'bri'}
_CHANGE_BDR = {
    'CHANGED_STATUS':'bcs','CHANGED_OUTPUT':'bco',
    'NEW_IN_POST':'bcn','MISSING_IN_POST':'bcm','NOCHANGE':'bcq',
    'SUPPRESSED_VOLATILE':'bcq','SUPPRESSED_NOISE':'bcq',
}

def _spill(s):
    return _STATUS_PILL.get(s.upper() if s else '',
                             u'<span class="pill pi">%s</span>' % he(s))

def _cpill(c):
    return _CHANGE_PILL.get(c, u'<span class="pill pg">%s</span>' % he(c.replace('_',' ')))

def _rag_dot(rag):
    cls = {'RED':'red','AMBER':'amb','GREEN':'grn','INCOMPLETE':'inc'}.get(rag,'grn')
    return u'<span class="rag-dot %s"></span>' % cls

def _render_out(text, status='', uid_prefix=''):
    text = (text or '').strip()
    if not text or text.lower().startswith('n/a'):
        return u'<span class="na">%s</span>' % he(text or u'\u2014')
    warn_cls = 'cc-out warn-out' if status in ('WARN','CRIT') else 'cc-out'
    lines = text.split('\n')
    esc   = he(text)
    if len(lines) <= 3 and len(text) < 180:
        return u'<span class="%s">%s</span>' % (warn_cls, esc)
    eid = uid_prefix + _uid()
    return (u'<div class="%s clip" id="%s">%s</div>'
            u'<button class="xbtn" onclick="xp(\'%s\',this)">&#9660; expand</button>'
            % (warn_cls, eid, esc, eid))

def _wrap_html(title, body):
    return (u'<!DOCTYPE html>\n<html lang="en">\n<head>\n'
            u'<meta charset="UTF-8">\n'
            u'<meta name="viewport" content="width=device-width,initial-scale=1.0">\n'
            u'<title>%s</title>\n'
            u'<style>%s</style>\n'
            u'</head>\n<body>\n%s\n'
            u'<script>%s</script>\n'
            u'</body>\n</html>') % (he(title), _CSS, body, _JS)


# ─────────────────────────────────────────────────────────────────────────────
# DOWNLOAD DATA SERIALISER
# Builds the window._dlData JSON blob embedded in the HTML.
# Each key maps to {headers, rows, ragCol, colWidths, sheetName}.
# ─────────────────────────────────────────────────────────────────────────────
import json as _json

def _jstr(v):
    """Safe JSON string — strip control chars that break JSON."""
    if v is None:
        return u''
    s = u(v)
    # Remove control characters (keep tab/newline as space)
    s = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', s)
    s = s.replace('\t', ' ').replace('\r', ' ')
    return s

def _build_dl_data_prepost(mode, server_data):
    """
    Build download dataset for PRE or POST mode.
    Returns dict with 'fleet_summary' and 'all_checks' keys.
    """
    # Sheet 1: fleet summary (one row per server)
    sum_headers = ['Hostname', 'RAG', 'Checks', 'CRIT', 'WARN', 'OK', 'INFO',
                   'Timestamp', 'Source File']
    sum_rows = []
    for s in server_data:
        rows = s.get('rows', [])
        sc = {}
        for r in rows:
            st = (r.get('status', '') or '').upper()
            sc[st] = sc.get(st, 0) + 1
        sum_rows.append([
            _jstr(s['hostname']),
            _jstr(s['rag']),
            str(len(rows)),
            str(sc.get('CRIT', 0)),
            str(sc.get('WARN', 0)),
            str(sc.get('OK',   0)),
            str(sc.get('INFO', 0)),
            _jstr(ts_fmt(s.get('ts', ''))),
            _jstr(os.path.basename(s.get('filename', ''))),
        ])

    # Sheet 2: all checks (one row per check per server)
    det_headers = ['Hostname', 'Section', 'Parameter', 'Status',
                   'Command', 'Output', 'Timestamp', 'Source File']
    det_rows = []
    for s in server_data:
        ts_s = ts_fmt(s.get('ts', ''))
        fn   = os.path.basename(s.get('filename', ''))
        for r in s.get('rows', []):
            det_rows.append([
                _jstr(s['hostname']),
                _jstr(r.get('section', '')),
                _jstr(r.get('parameter', '')),
                _jstr((r.get('status', '') or '').upper()),
                _jstr(r.get('command', '')),
                _jstr(r.get('output', '')),
                _jstr(ts_s),
                _jstr(fn),
            ])

    return {
        mode + '_summary': {
            'headers':   sum_headers,
            'rows':      sum_rows,
            'ragCol':    1,     # RAG column index
            'colWidths': [22, 10, 8, 6, 6, 6, 6, 20, 32],
            'sheetName': mode.upper() + ' Summary',
        },
        mode + '_checks': {
            'headers':   det_headers,
            'rows':      det_rows,
            'ragCol':    3,     # Status column
            'colWidths': [22, 16, 30, 10, 30, 50, 20, 32],
            'sheetName': mode.upper() + ' All Checks',
        },
    }


def _build_dl_data_compare(server_data):
    """
    Build download datasets for COMPARE mode.
    Returns dict with 'compare_summary' and 'compare_detail' keys.
    """
    # Summary: one row per server
    sum_headers = ['Hostname', 'RAG', 'Total Checks', 'No Change',
                   'Changed Status', 'Changed Output', 'New in POST',
                   'Missing in POST', 'Suppressed Volatile', 'Suppressed Noise',
                   'PRE File', 'POST File',
                   'PRE Missing', 'POST Missing', 'Fleet-wide Changes']
    sum_rows = []
    for s in server_data:
        crows = s.get('compare_rows', [])
        sc = {}
        for r in crows:
            ct = r.get('change_type', 'NOCHANGE')
            sc[ct] = sc.get(ct, 0) + 1
        fw_list = sorted(set(
            r.get('section', '') + '/' + r.get('parameter', '')
            for r in crows
            if r.get('is_fleet_wide') == 'TRUE'
        ))
        sum_rows.append([
            _jstr(s['hostname']),
            _jstr(s['rag']),
            str(len(crows)),
            str(sc.get('NOCHANGE', 0)),
            str(sc.get('CHANGED_STATUS', 0)),
            str(sc.get('CHANGED_OUTPUT', 0)),
            str(sc.get('NEW_IN_POST', 0)),
            str(sc.get('MISSING_IN_POST', 0)),
            str(sc.get('SUPPRESSED_VOLATILE', 0)),
            str(sc.get('SUPPRESSED_NOISE', 0)),
            _jstr(os.path.basename(s.get('pre_file', '') or '')),
            _jstr(os.path.basename(s.get('post_file', '') or '')),
            'TRUE' if s.get('state') == 'MISSING_PRE'  else 'FALSE',
            'TRUE' if s.get('state') == 'MISSING_POST' else 'FALSE',
            _jstr('; '.join(fw_list)),
        ])

    # Detail: one row per check per server
    det_headers = ['Hostname', 'Section', 'Parameter', 'Change Type',
                   'PRE Status', 'POST Status', 'Fleet-wide',
                   'Suppression Reason', 'PRE Output', 'POST Output', 'Advice']
    det_rows = []
    for s in server_data:
        for r in s.get('compare_rows', []):
            ct = r.get('change_type', '')
            adv = get_advice(r.get('section',''), r.get('parameter',''),
                             ct, r.get('pre_output',''), r.get('post_output',''))
            adv_txt = ('%s: %s' % (adv[0], adv[1])) if adv else ''
            # Strip SME suffix from advice for cleaner spreadsheet cell
            adv_txt = adv_txt.split(u'\u26a0')[0].strip()
            # Suppression reason
            supp_reason = ''
            if ct in ('SUPPRESSED_VOLATILE', 'SUPPRESSED_NOISE'):
                supp_reason = _SUPPRESS_REASON.get(
                    (r.get('section',''), r.get('parameter','')),
                    'Volatile field suppressed by smart-diff rule.')
            det_rows.append([
                _jstr(s['hostname']),
                _jstr(r.get('section', '')),
                _jstr(r.get('parameter', '')),
                _jstr(ct),
                _jstr(r.get('pre_status', '')),
                _jstr(r.get('post_status', '')),
                _jstr(r.get('is_fleet_wide', 'FALSE')),
                _jstr(supp_reason),
                _jstr(r.get('pre_output', '')),
                _jstr(r.get('post_output', '')),
                _jstr(adv_txt),
            ])

    return {
        'compare_summary': {
            'headers':   sum_headers,
            'rows':      sum_rows,
            'ragCol':    1,
            'colWidths': [22, 12, 12, 12, 14, 14, 12, 12, 16, 14, 30, 30, 8, 12, 40],
            'sheetName': 'COMPARE Summary',
        },
        'compare_detail': {
            'headers':   det_headers,
            'rows':      det_rows,
            'ragCol':    3,     # Change Type column
            'colWidths': [22, 16, 30, 20, 12, 12, 12, 40, 40, 40, 50],
            'sheetName': 'COMPARE Detail',
        },
    }


def _dl_data_script(dl_data):
    """Render window._dlData = {...} as an inline <script> block."""
    try:
        js_obj = _json.dumps(dl_data, ensure_ascii=False, separators=(',', ':'))
    except Exception:
        js_obj = '{}'
    return u'<script>window._dlData=%s;</script>' % js_obj


def _dl_fab(mode, ts, scopes):
    """
    Build the single floating download FAB button for the entire report.
    scopes = list of (label, data_key_csv, data_key_xlsx, csv_fname, xlsx_fname)
    Returns HTML for the fixed-position FAB.
    """
    items = u''
    for (label, dk_csv, dk_xlsx, csv_fn, xlsx_fn) in scopes:
        items += (
            u'<button class="dl-fab-item xlsx" '
            u'onclick="dlXLSX(\'{dk}\',\'{fn}\',this);event.stopPropagation();">'
            u'<span class="dl-spinner"></span>&#8595; {lbl} Excel</button>'
            u'<button class="dl-fab-item csv" '
            u'onclick="dlCSV(\'{dc}\',\'{cfn}\',this);event.stopPropagation();">'
            u'<span class="dl-spinner"></span>&#8595; {lbl} CSV</button>'
        ).format(lbl=label, dk=dk_xlsx, fn=xlsx_fn, dc=dk_csv, cfn=csv_fn)

    return (u'<div class="dl-fab" id="dl-fab">'
            u'<div class="dl-fab-menu" id="dl-fab-menu">%s</div>'
            u'<button class="dl-fab-main" onclick="dlFabToggle()">'
            u'&#8659; Download Report</button>'
            u'</div>') % items


# ─────────────────────────────────────────────────────────────────────────────
# HTML — PRE / POST PANEL
# ─────────────────────────────────────────────────────────────────────────────
def _build_prepost_panel(mode, server_data, panel_id):
    """
    server_data = list of dicts: {hostname, rag, rows, ts, filename}
                  sorted RED→AMBER→GREEN, then missing
    Returns HTML string for the tab panel content.
    """
    mlabel = mode.upper()

    # Dashboard counts
    n_total   = len(server_data)
    n_red     = sum(1 for s in server_data if s['rag'] == 'RED')
    n_amb     = sum(1 for s in server_data if s['rag'] == 'AMBER')
    n_grn     = sum(1 for s in server_data if s['rag'] == 'GREEN')
    n_ok_only = sum(1 for s in server_data if s['rag'] == 'GREEN' and s.get('rows'))
    n_missing = sum(1 for s in server_data if not s.get('rows'))

    def _dc(css, n, label, fkey, fval):
        return (u'<div class="dc %s" onclick="dashFilter(\'%s\',\'%s\',\'%s\',this)">'
                u'<span class="dc-n">%d</span><span class="dc-l">%s</span></div>') % (
            css, panel_id, fkey, fval, n, label)

    dash = (u'<div class="dash" style="grid-template-columns:repeat(5,1fr)">'
            + _dc('d-dim', n_total, 'Total Servers', 'ALL', '')
            + _dc('d-grn', n_grn,   'All Checks OK', 'RAG', 'GREEN')
            + _dc('d-amb', n_amb,   mlabel+' Warnings', 'HAS_WARN', '')
            + _dc('d-red', n_red,   mlabel+' Critical', 'HAS_CRIT', '')
            + _dc('d-nw',  n_missing, 'File Missing', 'MISSING', '')
            + u'</div>')

    # Missing files table
    missing_servers = [s for s in server_data if not s.get('rows')]
    missing_tbl_html = u''
    if missing_servers:
        missing_rows_html = u''
        for s in missing_servers:
            missing_rows_html += (
                u'<div class="missing-row">'
                u'<span class="missing-host">%s</span>'
                u'<span class="missing-file">%s_%s_&lt;YYYYMMDD&gt;_&lt;HHMMSS&gt;.csv</span>'
                u'<span class="missing-note">File not found in input directory. '
                u'Verify script ran on this host and copy_reports_to_central.py completed.</span>'
                u'</div>') % (he(s['hostname']), mode, he(s['hostname']))
        missing_tbl_html = (
            u'<div class="missing-tbl" id="%s-missing-tbl" style="display:none">'
            u'<div class="missing-hdr">&#9888; %d server(s) — %s file not found</div>'
            u'<div class="missing-row mhdr">'
            u'<span>Hostname</span><span>Expected Filename</span><span>Action</span></div>'
            u'%s</div>') % (panel_id, len(missing_servers), mlabel, missing_rows_html)

    # Server cards
    srv_html = u''
    for s in server_data:
        if not s.get('rows'):
            continue
        host  = s['hostname']
        rag   = s['rag']
        rows  = s['rows']
        ts_s  = ts_fmt(s.get('ts',''))
        fname = s.get('filename','')

        rag_cls = {'RED':'rag-red','AMBER':'rag-amb','GREEN':'rag-grn'}.get(rag,'rag-grn')
        dot_cls = {'RED':'red','AMBER':'amb','GREEN':'grn'}.get(rag,'grn')

        sc = {}
        for r in rows:
            st = (r.get('status','') or '').upper()
            sc[st] = sc.get(st, 0) + 1
        n_c = sc.get('CRIT',0); n_w = sc.get('WARN',0); n_o = sc.get('OK',0)
        count_html = u''
        if n_c: count_html += u'<span class="pill pc">%d CRIT</span>' % n_c
        if n_w: count_html += u'<span class="pill pw">%d WARN</span>' % n_w
        if n_o: count_html += u'<span class="pill po">%d OK</span>' % n_o

        has_crit = '1' if n_c > 0 else '0'
        has_warn = '1' if n_w > 0 else '0'

        # Build check rows grouped by section
        by_sec = {}
        sec_order = []
        for r in rows:
            sec = r.get('section','OTHER')
            if sec not in by_sec:
                sec_order.append(sec); by_sec[sec] = []
            by_sec[sec].append(r)

        chk_html = (u'<div class="checks-table">'
                    u'<div class="chk-hdr-row">'
                    u'<div class="cc">#</div>'
                    u'<div class="cc">Parameter</div>'
                    u'<div class="cc">Status</div>'
                    u'<div class="cc">Value Found at %s</div>'
                    u'</div>') % mlabel
        idx = 0
        for sec in sec_order:
            chk_html += u'<div class="chk-sec-hdr">%s</div>' % he(sec)
            for r in by_sec[sec]:
                idx += 1
                st  = (r.get('status','') or '').upper()
                bdr = _STATUS_BDR.get(st,'bri')
                chk_html += (
                    u'<div class="chk-row %s" data-st="%s">'
                    u'<div class="cc cc-num">%d</div>'
                    u'<div class="cc cc-param">%s</div>'
                    u'<div class="cc">%s</div>'
                    u'<div class="cc">%s</div>'
                    u'</div>') % (
                    bdr, st, idx,
                    he(r.get('parameter','')),
                    _spill(st),
                    _render_out(r.get('output',''), st, host))
        chk_html += u'</div>'

        srv_html += (
            u'<div class="srv-card %s" data-rag="%s" '
            u'data-has-crit="%s" data-has-warn="%s">'
            u'<div class="srv-hdr" onclick="toggleSrv(this)">'
            u'<span class="rag-dot %s"></span>'
            u'<span class="srv-name">%s</span>'
            u'<span class="srv-meta">'
            u'<span>%s</span>'
            u'<span>%s</span>'
            u'<span>%d checks</span>'
            u'</span>'
            u'<span class="srv-counts">%s</span>'
            u'<span class="chev">&#9660;</span>'
            u'</div>'
            u'<div class="srv-body">%s</div>'
            u'</div>') % (
            rag_cls, rag,
            has_crit, has_warn,
            dot_cls,
            he(host),
            he(ts_s),
            he(os.path.basename(fname)),
            len(rows),
            count_html,
            chk_html)

    # Filter bar
    fbar = (u'<div class="fbar">'
            u'<span class="flbl">Filter checks:</span>'
            u'<button class="fbtn sel" onclick="ppFilterPrepost(\'%s\',\'ALL\',this)">All</button>'
            u'<button class="fbtn" onclick="ppFilterPrepost(\'%s\',\'WARN\',this)">&#9888; Warnings</button>'
            u'<button class="fbtn" onclick="ppFilterPrepost(\'%s\',\'CRIT\',this)">&#10005; Critical</button>'
            u'<button class="fbtn" onclick="ppFilterPrepost(\'%s\',\'OK\',this)">&#10003; OK</button>'
            u'</div>') % (panel_id, panel_id, panel_id, panel_id)

    return (dash + missing_tbl_html + fbar
            + u'<div class="main" id="%s-srv-section">%s</div>' % (panel_id, srv_html))


# ─────────────────────────────────────────────────────────────────────────────
# HTML — COMPARE PANEL
# ─────────────────────────────────────────────────────────────────────────────
def _build_compare_panel(server_data, fleet_wide, pattern_details,
                         total_complete, panel_id, threshold_pct):
    """
    server_data = list of dicts: {hostname, rag, compare_rows, pre_file, post_file,
                                   pre_ts, post_ts, state}
    Returns HTML string for compare tab panel.
    """
    n_total  = len(server_data)
    n_red    = sum(1 for s in server_data if s['rag'] == 'RED')
    n_amb    = sum(1 for s in server_data if s['rag'] == 'AMBER')
    n_grn    = sum(1 for s in server_data if s['rag'] == 'GREEN')
    n_inc    = sum(1 for s in server_data if s['rag'] == 'INCOMPLETE')

    all_cmp_rows = []
    for s in server_data:
        all_cmp_rows.extend(s.get('compare_rows', []))

    n_cs = sum(1 for r in all_cmp_rows if r.get('change_type') == 'CHANGED_STATUS')
    n_co = sum(1 for r in all_cmp_rows if r.get('change_type') == 'CHANGED_OUTPUT')
    n_nm = sum(1 for r in all_cmp_rows
               if r.get('change_type') in ('NEW_IN_POST','MISSING_IN_POST'))

    # Sign-off badge
    if n_inc > 0:
        sob_cls, sob_icon, sob_txt, sob_sub = (
            'incomplete', u'\U0001f6ab',
            'INCOMPLETE \u2014 CANNOT SIGN OFF',
            'One or more servers are missing PRE or POST files. '
            'Comparison cannot be verified for all servers.')
    elif n_red > 0:
        sob_cls, sob_icon, sob_txt, sob_sub = (
            'action', u'\u26a0\ufe0f',
            'ACTION REQUIRED',
            'Health status regression detected on %d server(s). '
            'Cannot sign off until RED servers are remediated.' % n_red)
    elif n_amb > 0:
        sob_cls, sob_icon, sob_txt, sob_sub = (
            'review', u'\U0001f50d',
            'REVIEW REQUIRED',
            'Changes detected but no status regressions. '
            'Each AMBER server must be reviewed and documented before sign-off.')
    else:
        sob_cls, sob_icon, sob_txt, sob_sub = (
            'ready', u'\u2705',
            'READY FOR SIGN-OFF',
            'All servers healthy post-change. CAB sign-off can proceed.')

    signoff_html = (u'<div class="signoff %s">'
                    u'<span class="signoff-icon">%s</span>'
                    u'<div><div>%s</div>'
                    u'<div class="signoff-label">%s</div></div>'
                    u'</div>') % (sob_cls, sob_icon, sob_txt, he(sob_sub))

    # Dashboard — two rows
    def _dc(css, n, label, fkey, fval):
        return (u'<div class="dc %s" onclick="dashFilter(\'%s\',\'%s\',\'%s\',this)">'
                u'<span class="dc-n">%d</span><span class="dc-l">%s</span></div>') % (
            css, panel_id, fkey, fval, n, label)

    dash = (u'<div class="dash" style="grid-template-columns:repeat(4,1fr) repeat(4,1fr)">'
            + _dc('d-dim', n_total, 'Total Servers',      'ALL', '')
            + _dc('d-grn', n_grn,   'GREEN (No Change)',  'RAG', 'GREEN')
            + _dc('d-amb', n_amb,   'AMBER (Changed)',    'RAG', 'AMBER')
            + _dc('d-red', n_red,   'RED (Status Change)','RAG', 'RED')
            + _dc('d-red', n_cs,    'Changed Status',     'HAS_CHANGED_STATUS','')
            + _dc('d-amb', n_co,    'Changed Output',     'HAS_CHANGED_OUTPUT','')
            + _dc('d-nw',  n_nm,    'New / Missing',      'HAS_NEW_MISSING','')
            + _dc('d-nw',  n_inc,   'Incomplete',         'RAG','INCOMPLETE')
            + u'</div>')

    # Fleet-wide pattern box
    pattern_html = u''
    if pattern_details:
        prows = u''
        for (sec, param), info in sorted(pattern_details.items(),
                                          key=lambda x: -x[1]['pct']):
            prows += (u'<div class="pattern-row">'
                      u'<span class="pattern-sec">%s</span>'
                      u'<span class="pattern-param">%s</span>'
                      u'<span class="pattern-pct">%d/%d servers (%.0f%%)</span>'
                      u'</div>') % (he(sec), he(param),
                                    info['count'], total_complete, info['pct'])
        pattern_html = (u'<div class="pattern-box">'
                        u'<div class="pattern-hdr">&#9654; Fleet-wide patterns '
                        u'(&ge;%d%% of servers) &mdash; '
                        u'expected fleet changes, badges only, RAG not affected</div>'
                        u'%s</div>') % (threshold_pct, prows)

    # Incomplete servers table
    inc_servers = [s for s in server_data if s['rag'] == 'INCOMPLETE']
    inc_tbl_html = u''
    if inc_servers:
        inc_rows_html = u''
        for s in inc_servers:
            state = s.get('state','INCOMPLETE')
            state_lbl = {
                'MISSING_PRE':  u'<span class="pill pm">MISSING PRE</span>',
                'MISSING_POST': u'<span class="pill pw">MISSING POST</span>',
            }.get(state, u'<span class="pill pn">INCOMPLETE</span>')
            inc_rows_html += (
                u'<div class="missing-row">'
                u'<span class="missing-host">%s</span>'
                u'<span>%s</span>'
                u'<span class="missing-file">%s / %s</span>'
                u'</div>') % (
                he(s['hostname']), state_lbl,
                he(os.path.basename(s.get('pre_file','') or 'pre_'+s['hostname']+'_<TS>.csv')),
                he(os.path.basename(s.get('post_file','') or 'post_'+s['hostname']+'_<TS>.csv')))
        inc_tbl_html = (
            u'<div class="missing-tbl" id="%s-missing-tbl" style="display:none">'
            u'<div class="missing-hdr">&#9888; %d Incomplete server(s)</div>'
            u'<div class="missing-row mhdr">'
            u'<span>Hostname</span><span>State</span><span>PRE file / POST file</span></div>'
            u'%s</div>') % (panel_id, len(inc_servers), inc_rows_html)

    # Filter bar
    fbar = (u'<div class="fbar" id="%s-fbar">'
            u'<span class="flbl">Show:</span>'
            u'<button class="fbtn sel" id="%s-fall" '
            u'onclick="cmpFleetFilter(\'%s\',\'ALL\',this)">All Servers</button>'
            u'<button class="fbtn" onclick="cmpFleetFilter(\'%s\',\'RED\',this)">&#10006; RED</button>'
            u'<button class="fbtn" onclick="cmpFleetFilter(\'%s\',\'AMBER\',this)">&#9888; AMBER</button>'
            u'<button class="fbtn" onclick="cmpFleetFilter(\'%s\',\'GREEN\',this)">&#10003; GREEN</button>'
            u'</div>') % (panel_id, panel_id, panel_id, panel_id, panel_id, panel_id)

    # Server cards
    complete_servers = [s for s in server_data if s['rag'] != 'INCOMPLETE']
    srv_html = u''

    for s in complete_servers:
        host = s['hostname']
        rag  = s['rag']
        cmp_rows = s.get('compare_rows', [])
        pre_fname  = os.path.basename(s.get('pre_file','')  or '')
        post_fname = os.path.basename(s.get('post_file','') or '')
        pre_ts  = ts_fmt(s.get('pre_ts',''))
        post_ts = ts_fmt(s.get('post_ts',''))

        rag_cls = {'RED':'rag-red','AMBER':'rag-amb','GREEN':'rag-grn'}.get(rag,'rag-grn')
        dot_cls = {'RED':'red','AMBER':'amb','GREEN':'grn'}.get(rag,'grn')

        n_cs_srv = sum(1 for r in cmp_rows if r.get('change_type')=='CHANGED_STATUS')
        n_co_srv = sum(1 for r in cmp_rows if r.get('change_type')=='CHANGED_OUTPUT')
        n_nm_srv = sum(1 for r in cmp_rows if r.get('change_type') in ('NEW_IN_POST','MISSING_IN_POST'))
        n_nc_srv = sum(1 for r in cmp_rows if r.get('change_type')=='NOCHANGE')

        count_html = u''
        if n_cs_srv: count_html += u'<span class="pill pg">%d status&#8209;chg</span>' % n_cs_srv
        if n_co_srv: count_html += u'<span class="pill pi">%d out&#8209;chg</span>'    % n_co_srv
        if n_nm_srv: count_html += u'<span class="pill pn">%d new/miss</span>'         % n_nm_srv
        # Suppressed (SUPPRESSED_VOLATILE/NOISE) treated as NOCHANGE — not shown in summary pills
        if n_nc_srv: count_html += u'<span class="pill pq">%d no&#8209;chg</span>'     % n_nc_srv

        has_cs = '1' if n_cs_srv > 0 else '0'
        has_co = '1' if (n_co_srv > 0 or n_cs_srv > 0) else '0'
        has_nm = '1' if n_nm_srv > 0 else '0'

        card_id = 'cmp_%s' % re.sub(r'[^a-z0-9]','_', host.lower())

        # Count suppressed rows for this server

        # Compare check rows table
        cmp_tbl = (u'<div class="checks-table" id="%s">'
                   u'<div style="padding:6px 14px;background:var(--bg3);'
                   u'display:flex;gap:8px;align-items:center;flex-wrap:wrap;'
                   u'border-bottom:1px solid var(--bd);">'
                   u'<span style="font-family:var(--mono);font-size:10px;'
                   u'color:var(--dim);font-weight:600;letter-spacing:.07em;text-transform:uppercase;">Show:</span>'
                   u'<button class="fbtn sel" data-filter="CHANGED" onclick="filterRows(\'%s\',\'CHANGED\',this)">&#9651; All Changes</button>'
                   u'<button class="fbtn" data-filter="CHANGED_STATUS" onclick="filterRows(\'%s\',\'CHANGED_STATUS\',this)">&#9670; Status&#8209;Changed</button>'
                   u'<button class="fbtn" data-filter="CHANGED_OUTPUT" onclick="filterRows(\'%s\',\'CHANGED_OUTPUT\',this)">Output Changed</button>'
                   u'<button class="fbtn" data-filter="NEW_MISSING" onclick="filterRows(\'%s\',\'NEW_MISSING\',this)">New / Missing</button>'
                   u'<button class="fbtn" data-filter="NOCHANGE" onclick="filterRows(\'%s\',\'NOCHANGE\',this)">Unchanged</button>'
                   u'<button class="fbtn" data-filter="ALL" onclick="filterRows(\'%s\',\'ALL\',this)">All Checks</button>'
                   u'</div>'
                   u'<div class="cmp-hdr-row">'
                   u'<div class="cc">#</div>'
                   u'<div class="cc">Section</div>'
                   u'<div class="cc">Parameter</div>'
                   u'<div class="cc">Change</div>'
                   u'<div class="cc">PRE value</div>'
                   u'<div class="cc">POST value</div>'
                   u'</div>') % (card_id, card_id, card_id, card_id, card_id, card_id, card_id)

        # Sort: CHANGED_STATUS first, then CHANGED_OUTPUT/NEW/MISSING,
        #       then SUPPRESSED_NOISE, SUPPRESSED_VOLATILE, then NOCHANGE
        def _sort_key(r):
            ct = r.get('change_type','NOCHANGE')
            return {'CHANGED_STATUS':0,'CHANGED_OUTPUT':1,
                    'NEW_IN_POST':2,'MISSING_IN_POST':3,
                    'SUPPRESSED_NOISE':9,'SUPPRESSED_VOLATILE':9,'NOCHANGE':9}.get(ct,5)

        idx = 0
        for r in sorted(cmp_rows, key=_sort_key):
            idx += 1
            ct      = r.get('change_type','NOCHANGE')
            sec     = r.get('section','')
            param   = r.get('parameter','')
            pre_out = r.get('pre_output','') or ''
            post_out= r.get('post_output','') or ''
            bdr     = _CHANGE_BDR.get(ct,'bcq')
            is_fw   = (sec, param) in fleet_wide
            fw_badge= u' <span class="fleet-badge">FLEET-WIDE</span>' if is_fw else u''

            supp_reason = u''  # suppressed rows treated as NOCHANGE — no special badge

            # Diff display
            if ct in ('CHANGED_STATUS', 'CHANGED_OUTPUT'):
                pre_html, post_html = _smart_diff_html(pre_out, post_out, sec, param)
            elif ct == 'MISSING_IN_POST':
                pre_html  = he(pre_out) if pre_out else u'<span class="na">\u2014</span>'
                post_html = u'<span class="na">MISSING IN POST</span>'
            elif ct == 'NEW_IN_POST':
                pre_html  = u'<span class="na">NOT IN PRE</span>'
                post_html = he(post_out) if post_out else u'<span class="na">\u2014</span>'
            else:
                txt = he(pre_out or post_out)
                pre_html = post_html = txt

            pre_eid  = _uid()
            post_eid = _uid()

            def _diff_cell(html_content, cell_cls, eid):
                if len(html_content) > 300:
                    return (u'<div class="%s diff-cell clip" id="%s">%s</div>'
                            u'<button class="xbtn" onclick="xp(\'%s\',this)">&#9660; expand</button>'
                            % (cell_cls, eid, html_content, eid))
                return u'<div class="%s diff-cell">%s</div>' % (cell_cls, html_content)

            # Advice
            advice_html = u''
            adv = get_advice(sec, param, ct, pre_out, post_out)
            if adv:
                sev, txt = adv
                adv_cls = {'CRITICAL':'adv-crit','WARNING':'adv-warn'}.get(sev,'adv-info')
                adv_txt_html = re.sub(r'`([^`]+)`', r'<code>\1</code>', he(txt))
                adv_txt_html = adv_txt_html.replace(u'\n', u'<br>')
                sme_marker = he(u'\u26a0\ufe0f  DISRUPTIVE ACTION')
                if sme_marker in adv_txt_html:
                    parts = adv_txt_html.split(sme_marker, 1)
                    adv_txt_html = (parts[0].rstrip(u'<br>') +
                        u'<div class="sme-warn">&#9888; DISRUPTIVE ACTION &mdash; '
                        u'Consult SME/TRM BEFORE executing. '
                        u'Requires change-window approval and rollback plan.</div>')
                advice_html = (u'<div class="advice %s">'
                               u'<div class="adv-hdr">&#9656; %s</div>%s</div>') % (
                    adv_cls, he(sev), adv_txt_html)

            hidden_cls = ' hidden' if ct in ('NOCHANGE', 'SUPPRESSED_VOLATILE', 'SUPPRESSED_NOISE') else ''

            cmp_tbl += (
                u'<div class="cmp-row %s%s" data-ct="%s">'
                u'<div class="cc cc-num">%d</div>'
                u'<div class="cc cc-sec">%s</div>'
                u'<div class="cc cc-param">%s%s</div>'
                u'<div class="cc">%s%s</div>'
                u'<div class="cc" style="padding:0;flex-direction:column">%s</div>'
                u'<div class="cc" style="padding:0;flex-direction:column">%s%s</div>'
                u'</div>') % (
                bdr, hidden_cls, ct,
                idx,
                he(sec), he(param), fw_badge,
                _cpill(ct), supp_reason,
                _diff_cell(pre_html, 'diff-pre', pre_eid),
                _diff_cell(post_html, 'diff-post', post_eid), advice_html)

        cmp_tbl += u'</div>'

        srv_html += (
            u'<div class="srv-card %s" data-rag="%s" '
            u'data-has-cs="%s" data-has-co="%s" data-has-nm="%s">'
            u'<div class="srv-hdr" onclick="toggleSrv(this)">'
            u'<span class="rag-dot %s"></span>'
            u'<span class="srv-name">%s</span>'
            u'<span class="srv-meta">'
            u'<span>PRE: %s</span>'
            u'<span>POST: %s</span>'
            u'<span>%d checks</span>'
            u'</span>'
            u'<span class="srv-counts">%s</span>'
            u'<span class="chev">&#9660;</span>'
            u'</div>'
            u'<div class="srv-body">%s</div>'
            u'</div>') % (
            rag_cls, rag,
            has_cs, has_co, has_nm,
            dot_cls,
            he(host),
            he(pre_fname), he(post_fname),
            len(cmp_rows),
            count_html,
            cmp_tbl)

    return (signoff_html + dash + pattern_html + inc_tbl_html + fbar
            + u'<div class="main" id="%s-srv-section">%s</div>' % (panel_id, srv_html))


# ─────────────────────────────────────────────────────────────────────────────
# FULL HTML REPORT BUILDER
# ─────────────────────────────────────────────────────────────────────────────
def build_html_report(mode, pre_data, post_data, compare_data,
                      fleet_wide, pattern_details, ts, threshold_pct,
                      html_path):
    """
    mode: 'pre' | 'post' | 'compare'
    *_data: list of per-server dicts as built by process_* functions.
    """
    tabs_html   = u''
    panels_html = u''
    tab_defs = []

    if mode in ('pre', 'both') and pre_data is not None:
        tab_defs.append(('pre',     'PRE',     'panel-pre'))
    if mode in ('post', 'both') and post_data is not None:
        tab_defs.append(('post',    'POST',    'panel-post'))
    if mode in ('compare', 'both') and compare_data is not None:
        tab_defs.append(('compare', 'COMPARE', 'panel-compare'))

    for i, (tid, tlabel, pid) in enumerate(tab_defs):
        active = ' active' if i == 0 else ''
        tabs_html += (u'<div class="tab%s" id="tab-%s" onclick="showTab(\'%s\')">%s</div>'
                      % (active, tid, tid, tlabel))

    for i, (tid, tlabel, pid) in enumerate(tab_defs):
        active = ' active' if i == 0 else ''
        if tid == 'pre' and pre_data is not None:
            panel_body = _build_prepost_panel('pre', pre_data, pid)
        elif tid == 'post' and post_data is not None:
            panel_body = _build_prepost_panel('post', post_data, pid)
        elif tid == 'compare' and compare_data is not None:
            total_complete = sum(1 for s in compare_data if s['rag'] != 'INCOMPLETE')
            panel_body = _build_compare_panel(
                compare_data, fleet_wide, pattern_details,
                total_complete, pid, threshold_pct)
        else:
            panel_body = u'<div class="main"><p>No data.</p></div>'

        panels_html += (u'<div class="tab-panel%s" id="%s">%s</div>'
                        % (active, pid, panel_body))

    ts_d   = ts_fmt(ts)
    n_pre  = len(pre_data)     if pre_data     else 0
    n_post = len(post_data)    if post_data    else 0
    n_cmp  = len(compare_data) if compare_data else 0

    # Build the single FAB download button with all available data scopes
    fab_scopes = []
    if compare_data is not None:
        fab_scopes.append(('Compare Summary', 'compare_summary', 'compare_summary',
                           'fleet_compare_summary.csv', 'fleet_compare_summary.xlsx'))
        fab_scopes.append(('All Changes', 'compare_detail', 'compare_detail',
                           'fleet_compare_all_changes.csv', 'fleet_compare_all_changes.xlsx'))
    if pre_data is not None:
        fab_scopes.append(('PRE Summary', 'pre_summary', 'pre_summary',
                           'fleet_pre_summary.csv', 'fleet_pre_summary.xlsx'))
        fab_scopes.append(('PRE Checks', 'pre_checks', 'pre_checks',
                           'fleet_pre_all_checks.csv', 'fleet_pre_all_checks.xlsx'))
    if post_data is not None:
        fab_scopes.append(('POST Summary', 'post_summary', 'post_summary',
                           'fleet_post_summary.csv', 'fleet_post_summary.xlsx'))
        fab_scopes.append(('POST Checks', 'post_checks', 'post_checks',
                           'fleet_post_all_checks.csv', 'fleet_post_all_checks.xlsx'))
    fab_html = _dl_fab(mode, ts, fab_scopes)

    body = (u'<div class="page-hdr">'
            u'<div class="page-title">Fleet Pre/Post Report &mdash; '
            u'<span>%s MODE</span></div>'
            u'<div class="page-meta">'
            u'<span>Generated: %s</span>'
            u'<span>PRE: %d servers</span>'
            u'<span>POST: %d servers</span>'
            u'<span>COMPARE pairs: %d</span>'
            u'<span>Python %s &bull; v%s</span>'
            u'</div>'
            u'<div class="dev-credit">Developed By: <span>Navanath Dhavale</span></div>'
            u'</div>'
            u'<div class="tab-bar">%s</div>'
            u'%s') % (
        mode.upper(), he(ts_d),
        n_pre, n_post, n_cmp,
        he(PY_STR), VERSION,
        tabs_html, panels_html)

    # Extra JS for prepost filter (per-server check row filter)
    extra_js = u"""
function ppFilterPrepost(panelId,st,btnEl){
  // ── Update filter button highlight
  var btns=document.querySelectorAll('#'+panelId+'-fbar .fbtn');
  for(var i=0;i<btns.length;i++){btns[i].className=btns[i].className.replace(/\\bsel\\b/,'').trim();}
  if(btnEl)btnEl.className+=' sel';

  // ── Step 1: show/hide every chk-row in this panel
  var rows=document.querySelectorAll('#'+panelId+'-srv-section .chk-row');
  for(var i=0;i<rows.length;i++){
    var r=rows[i];
    var rs=r.getAttribute('data-st')||'INFO';
    var show=(st==='ALL'||rs===st);
    if(show){r.className=r.className.replace(/\\bhidden\\b/,'').trim();}
    else if(r.className.indexOf('hidden')<0){r.className+=' hidden';}
  }

  // ── Step 2: per checks-table, hide sections that have no visible rows
  var tables=document.querySelectorAll('#'+panelId+'-srv-section .checks-table');
  for(var t=0;t<tables.length;t++){
    var tbl=tables[t];
    var children=tbl.childNodes;
    var currentSecHdr=null;
    var currentSecHasVisible=false;
    var totalVisible=0;

    for(var c=0;c<children.length;c++){
      var child=children[c];
      if(child.nodeType!==1)continue;  // skip text nodes
      var cls=child.className||'';

      if(cls.indexOf('chk-sec-hdr')>=0){
        // Commit result for previous section
        if(currentSecHdr!==null){
          if(currentSecHasVisible){
            currentSecHdr.style.display='';
          } else {
            currentSecHdr.style.display='none';
          }
        }
        // Start tracking new section
        currentSecHdr=child;
        currentSecHasVisible=false;
      } else if(cls.indexOf('chk-row')>=0){
        if(child.className.indexOf('hidden')<0){
          currentSecHasVisible=true;
          totalVisible++;
        }
      }
    }
    // Commit last section
    if(currentSecHdr!==null){
      currentSecHdr.style.display=(currentSecHasVisible)?'':'none';
    }

    // ── Step 3: show/hide empty-state message for this table
    var emptyMsg=tbl.querySelector('.filter-empty-msg');
    if(st!=='ALL'){
      if(totalVisible===0){
        if(!emptyMsg){
          emptyMsg=document.createElement('div');
          emptyMsg.className='filter-empty-msg';
          tbl.appendChild(emptyMsg);
        }
        var label=(st==='WARN')?'Warnings':(st==='CRIT')?'Critical':'OK';
        emptyMsg.innerHTML='<span>&#10003; No '+label+' checks for this server</span>';
        emptyMsg.style.display='';
      } else {
        if(emptyMsg)emptyMsg.style.display='none';
      }
    } else {
      if(emptyMsg)emptyMsg.style.display='none';
    }
  }

  // ── Step 4: auto-expand server cards that have matching rows; handle cards with none
  var cards=document.querySelectorAll('#'+panelId+'-srv-section .srv-card');
  for(var k=0;k<cards.length;k++){
    var card=cards[k];
    var cardRows=card.querySelectorAll('.chk-row');
    var visibleInCard=0;
    for(var v=0;v<cardRows.length;v++){
      if(cardRows[v].className.indexOf('hidden')<0)visibleInCard++;
    }
    var body=card.querySelector('.srv-body');
    var hdr=card.querySelector('.srv-hdr');
    if(st!=='ALL'){
      if(visibleInCard>0){
        // Auto-expand cards that have matches
        if(body&&body.className.indexOf('open')<0){
          body.className+=' open';
          if(hdr)hdr.className+=' open';
        }
      }
    }
  }
}
function cmpFleetFilter(panelId,rag,btnEl){
  var btns=document.querySelectorAll('#'+panelId+'-fbar .fbtn');
  for(var i=0;i<btns.length;i++){btns[i].className=btns[i].className.replace(/\\bsel\\b/,'').trim();}
  if(btnEl)btnEl.className+=' sel';
  var cards=document.querySelectorAll('#'+panelId+'-srv-section .srv-card');
  for(var i=0;i<cards.length;i++){
    var c=cards[i];
    var r=c.getAttribute('data-rag')||'';
    var show=(rag==='ALL'||r===rag);
    if(show){c.className=c.className.replace(/\\bhidden\\b/,'').trim();}
    else if(c.className.indexOf('hidden')<0){c.className+=' hidden';}
    if(show&&rag!=='ALL'&&rag!=='GREEN'){
      var body=c.querySelector('.srv-body');
      var hdr=c.querySelector('.srv-hdr');
      if(body&&body.className.indexOf('open')<0){body.className+=' open';}
      if(hdr &&hdr.className.indexOf('open')<0) {hdr.className+=' open';}
    }
  }
}
"""
    # ── Collect download data and serialise as JSON
    dl_data = {}
    if pre_data is not None:
        dl_data.update(_build_dl_data_prepost('pre', pre_data))
    if post_data is not None:
        dl_data.update(_build_dl_data_prepost('post', post_data))
    if compare_data is not None:
        dl_data.update(_build_dl_data_compare(compare_data))

    dl_data_script = _dl_data_script(dl_data)

    full_js = _JS + extra_js
    doc = (u'<!DOCTYPE html>\n<html lang="en">\n<head>\n'
           u'<meta charset="UTF-8">\n'
           u'<meta name="viewport" content="width=device-width,initial-scale=1.0">\n'
           u'<title>Fleet Pre/Post Report - %s - %s</title>\n'
           u'<style>%s</style>\n'
           u'%s\n'
           u'</head>\n<body>\n%s\n'
           u'%s\n'
           u'<div id="dl-toast" class="dl-toast"></div>\n'
           u'<div class="foot">'
           u'<span>consolidate_pre_post_compare.py v%s &bull; Python %s</span>'
           u'<span>Generated: %s</span>'
           u'</div>\n'
           u'<script>%s</script>\n'
           u'</body>\n</html>') % (
        mode.upper(), he(ts_d), _CSS,
        dl_data_script,
        body, fab_html, VERSION, he(PY_STR), he(ts_d), full_js)

    try:
        with open_utf8_w(html_path) as fh:
            fh.write(doc)
        set_permissions(html_path)
        return True
    except Exception as exc:
        _err('Cannot write HTML: %s' % exc)
        return False


# ─────────────────────────────────────────────────────────────────────────────
# PROCESSING — PRE / POST MODE
# ─────────────────────────────────────────────────────────────────────────────
def process_prepost(mode, indir, outdir, ts):
    _step('%s MODE — scanning %s' % (mode.upper(), indir))
    host_files = discover_files(indir, mode)
    if not host_files:
        _warn('No %s_*.csv files found in %s' % (mode, indir))

    server_data = []
    all_rows_csv = []

    for host in sorted(host_files.keys()):
        latest_ts, latest_path = host_files[host][-1]
        rows = _read_csv(latest_path)
        if not rows:
            _warn('No data rows in %s' % latest_path)
            server_data.append({'hostname': host, 'rag': 'GREEN',
                                 'rows': [], 'ts': latest_ts, 'filename': latest_path})
            continue

        rag = server_rag_prepost(rows)
        server_data.append({
            'hostname': host, 'rag': rag,
            'rows': rows, 'ts': latest_ts, 'filename': latest_path,
        })

        for r in rows:
            all_rows_csv.append({
                'hostname':  host,
                'section':   r.get('section',''),
                'parameter': r.get('parameter',''),
                'command':   r.get('command',''),
                'status':    r.get('status',''),
                'output':    r.get('output',''),
                'timestamp': ts_fmt(latest_ts),
                'source_file': os.path.basename(latest_path),
            })

    # Sort: RED → AMBER → GREEN
    _RAG_ORDER = {'RED': 0, 'AMBER': 1, 'GREEN': 2}
    server_data.sort(key=lambda s: (_RAG_ORDER.get(s['rag'], 3),
                                    s['hostname']))

    # Write CSV
    csv_path = os.path.join(outdir, 'consolidated_%s_%s.csv' % (mode, ts))
    csv_fields = ['hostname','section','parameter','command',
                  'status','output','timestamp','source_file']
    if _write_csv(csv_path, csv_fields, all_rows_csv):
        _ok('CSV:  %s' % csv_path)

    # Counts
    n_total = len(server_data)
    n_red   = sum(1 for s in server_data if s['rag'] == 'RED')
    n_amb   = sum(1 for s in server_data if s['rag'] == 'AMBER')
    n_grn   = sum(1 for s in server_data if s['rag'] == 'GREEN')
    print()
    print('  %s%s SUMMARY%s' % (BOLD, mode.upper(), RST))
    print('  Total servers : %d' % n_total)
    print('  %sGREEN%s         : %d' % (GRN, RST, n_grn))
    print('  %sAMBER%s         : %d' % (YLW, RST, n_amb))
    print('  %sRED%s           : %d' % (RED, RST, n_red))
    print()

    return server_data, csv_path


# ─────────────────────────────────────────────────────────────────────────────
# PROCESSING — COMPARE MODE
# ─────────────────────────────────────────────────────────────────────────────
def process_compare(indir, outdir, ts, threshold_pct):
    _step('COMPARE MODE — scanning %s' % indir)
    pairs = match_pre_post_pairs(indir)
    if not pairs:
        _warn('No matching PRE/POST pairs found in %s' % indir)

    server_data     = []
    all_detail_rows = []  # for detail CSV
    summary_rows    = []  # for summary CSV

    for host in sorted(pairs.keys()):
        p = pairs[host]
        state = p['state']

        if state != 'COMPLETE':
            server_data.append({
                'hostname':    host,
                'rag':         'INCOMPLETE',
                'compare_rows': [],
                'pre_file':    p.get('pre',''),
                'post_file':   p.get('post',''),
                'pre_ts':      p.get('pre_ts',''),
                'post_ts':     p.get('post_ts',''),
                'state':       state,
            })
            summary_rows.append({
                'hostname':             host,
                'rag_status':           'INCOMPLETE',
                'pre_file':             os.path.basename(p.get('pre','') or ''),
                'post_file':            os.path.basename(p.get('post','') or ''),
                'total_checks':         '0',
                'nochange_count':       '0',
                'changed_output_count': '0',
                'changed_status_count': '0',
                'new_in_post_count':    '0',
                'missing_in_post_count':'0',
                'pre_missing':          'TRUE' if state=='MISSING_PRE'  else 'FALSE',
                'post_missing':         'TRUE' if state=='MISSING_POST' else 'FALSE',
                'fleet_wide_changes':   '',
            })
            continue

        pre_rows  = _read_csv(p['pre'])
        post_rows = _read_csv(p['post'])

        # Index by (section, parameter)
        pre_idx  = {}
        post_idx = {}
        for r in pre_rows:
            key = (r.get('section',''), r.get('parameter',''))
            pre_idx[key] = r
        for r in post_rows:
            key = (r.get('section',''), r.get('parameter',''))
            post_idx[key] = r

        all_keys = sorted(set(list(pre_idx.keys()) + list(post_idx.keys())))
        cmp_rows = []
        stats    = {}

        for key in all_keys:
            pre_r  = pre_idx.get(key)
            post_r = post_idx.get(key)
            ct     = classify_change(pre_r, post_r)
            stats[ct] = stats.get(ct, 0) + 1
            sec, param = key
            cmp_rows.append({
                'hostname':    host,
                'section':     sec,
                'parameter':   param,
                'command':     (post_r or pre_r or {}).get('command',''),
                'pre_status':  (pre_r  or {}).get('status',''),
                'post_status': (post_r or {}).get('status',''),
                'change_type': ct,
                'pre_output':  (pre_r  or {}).get('output',''),
                'post_output': (post_r or {}).get('output',''),
            })

        rag = server_rag_compare(cmp_rows)

        server_data.append({
            'hostname':    host,
            'rag':         rag,
            'compare_rows': cmp_rows,
            'pre_file':    p['pre'],
            'post_file':   p['post'],
            'pre_ts':      p['pre_ts'],
            'post_ts':     p['post_ts'],
            'state':       state,
        })
        all_detail_rows.extend(cmp_rows)

        summary_rows.append({
            'hostname':             host,
            'rag_status':           rag,
            'pre_file':             os.path.basename(p['pre']),
            'post_file':            os.path.basename(p['post']),
            'total_checks':         str(len(cmp_rows)),
            'nochange_count':           str(stats.get('NOCHANGE',0)),
            'changed_output_count':     str(stats.get('CHANGED_OUTPUT',0)),
            'changed_status_count':     str(stats.get('CHANGED_STATUS',0)),
            'new_in_post_count':        str(stats.get('NEW_IN_POST',0)),
            'missing_in_post_count':    str(stats.get('MISSING_IN_POST',0)),
            'suppressed_volatile_count':str(stats.get('SUPPRESSED_VOLATILE',0)),
            'suppressed_noise_count':   str(stats.get('SUPPRESSED_NOISE',0)),
            'pre_missing':          'FALSE',
            'post_missing':         'FALSE',
            'fleet_wide_changes':   '',   # filled in after fleet-wide detection
        })

    # Fleet-wide pattern detection
    total_complete = sum(1 for s in server_data if s['rag'] != 'INCOMPLETE')
    fleet_wide, pattern_details = detect_fleet_patterns(
        all_detail_rows, total_complete, threshold_pct)

    # Tag detail rows with fleet-wide flag
    for r in all_detail_rows:
        key = (r.get('section',''), r.get('parameter',''))
        r['is_fleet_wide'] = 'TRUE' if key in fleet_wide else 'FALSE'
        adv = get_advice(r['section'], r['parameter'], r['change_type'],
                         r.get('pre_output',''), r.get('post_output',''))
        r['advice'] = ('%s: %s' % (adv[0], adv[1])) if adv else ''

    # Tag summary rows with fleet-wide changes list
    for s in server_data:
        host = s['hostname']
        host_fw = []
        for r in all_detail_rows:
            if r.get('hostname') == host and r.get('is_fleet_wide') == 'TRUE':
                host_fw.append('%s/%s' % (r['section'], r['parameter']))
        # Find matching summary row and update
        for sr in summary_rows:
            if sr['hostname'] == host:
                sr['fleet_wide_changes'] = '; '.join(sorted(set(host_fw)))
                break

    # Sort: RED → AMBER → GREEN → INCOMPLETE
    _RAG_ORDER = {'RED':0,'AMBER':1,'GREEN':2,'INCOMPLETE':3}
    server_data.sort(key=lambda s: (_RAG_ORDER.get(s['rag'],4), s['hostname']))
    summary_rows.sort(key=lambda s: (_RAG_ORDER.get(s['rag_status'],4), s['hostname']))

    # Write CSVs
    summary_fields = ['hostname','rag_status','pre_file','post_file',
                      'total_checks','nochange_count','changed_output_count',
                      'changed_status_count','new_in_post_count','missing_in_post_count',
                      'pre_missing','post_missing','fleet_wide_changes']
    detail_fields  = ['hostname','section','parameter','command',
                      'pre_status','post_status','change_type',
                      'pre_output','post_output','is_fleet_wide','advice']

    sum_path    = os.path.join(outdir, 'consolidated_compare_%s_summary.csv' % ts)
    detail_path = os.path.join(outdir, 'consolidated_compare_%s_detail.csv'  % ts)

    if _write_csv(sum_path,    summary_fields, summary_rows):
        _ok('Summary CSV : %s' % sum_path)
    if _write_csv(detail_path, detail_fields,  all_detail_rows):
        _ok('Detail CSV  : %s' % detail_path)

    # Print summary
    n_total = len(server_data)
    n_red   = sum(1 for s in server_data if s['rag']=='RED')
    n_amb   = sum(1 for s in server_data if s['rag']=='AMBER')
    n_grn   = sum(1 for s in server_data if s['rag']=='GREEN')
    n_inc   = sum(1 for s in server_data if s['rag']=='INCOMPLETE')
    print()
    print('  %sCOMPARE SUMMARY%s' % (BOLD, RST))
    print('  Total servers  : %d' % n_total)
    print('  %sGREEN%s          : %d' % (GRN, RST, n_grn))
    print('  %sAMBER%s          : %d' % (YLW, RST, n_amb))
    print('  %sRED%s            : %d' % (RED, RST, n_red))
    if n_inc:
        print('  %sINCOMPLETE%s    : %d' % (CYN, RST, n_inc))
    if pattern_details:
        print('  Fleet patterns : %d (>=%d%%)' % (len(pattern_details), threshold_pct))
    print()

    return server_data, fleet_wide, pattern_details, sum_path, detail_path


# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────
def _usage():
    print('%sconsolidate_pre_post_compare.py v%s%s' % (BOLD, VERSION, RST))
    print()
    print('%sUSAGE:%s' % (BOLD, RST))
    print('  python consolidate_pre_post_compare.py {pre|post|compare} [input_dir] [options]')
    print()
    print('  input_dir is OPTIONAL.  Default: %s' % INDIR)
    print()
    print('%sOPTIONS:%s' % (BOLD, RST))
    print('  --out-dir <dir>            Output dir  [default: %s]' % OUTDIR)
    print('  --pattern-threshold <n>    Fleet-wide %% threshold  [default: %d]' % DEFAULT_PATTERN_THRESHOLD)
    print()
    print('%sEXAMPLES:%s' % (BOLD, RST))
    print('  # Simplest — uses default input dir (%s):' % INDIR)
    print('  python consolidate_pre_post_compare.py pre')
    print('  python consolidate_pre_post_compare.py post')
    print('  python consolidate_pre_post_compare.py compare')
    print('  python consolidate_pre_post_compare.py compare --pattern-threshold 80')
    print()
    print('  # Override input directory explicitly:')
    print('  python consolidate_pre_post_compare.py pre     /custom/path/')
    print('  python consolidate_pre_post_compare.py compare /custom/path/ --pattern-threshold 70')
    print()
    print('%sOUTPUT:%s  %s/' % (BOLD, RST, OUTDIR))


def _parse_args(argv):
    args = {
        'mode':      None,
        'indir':     None,
        'outdir':    OUTDIR,
        'threshold': DEFAULT_PATTERN_THRESHOLD,
    }
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ('-h','--help'):
            _usage(); sys.exit(0)
        elif a in ('pre','post','compare') and args['mode'] is None:
            args['mode'] = a; i += 1
        elif a == '--out-dir' and i+1 < len(argv):
            args['outdir'] = argv[i+1]; i += 2
        elif a == '--pattern-threshold' and i+1 < len(argv):
            try:    args['threshold'] = int(argv[i+1])
            except: pass
            i += 2
        elif not args['indir'] and os.path.isdir(a):
            args['indir'] = a; i += 1
        else:
            i += 1
    return args


def main():
    print()
    print('%s%s%s' % (BOLD, '='*58, RST))
    print('%s  consolidate_pre_post_compare.py v%s   Python %s%s' % (BOLD, VERSION, PY_STR, RST))
    print('%s  %s%s' % (BOLD, time.strftime('%Y-%m-%d %H:%M:%S'), RST))
    print('%s%s%s' % (BOLD, '='*58, RST))

    args = _parse_args(sys.argv[1:])

    if not args['mode']:
        _err('Mode required: pre | post | compare')
        _usage(); sys.exit(2)

    indir = args['indir'] or INDIR
    using_default = not args['indir']
    if not os.path.isdir(indir):
        _err('Input directory not found: %s' % indir)
        if using_default:
            _err('Default input dir is %s' % INDIR)
            _err('Create it or pass a path explicitly:  python consolidate_pre_post_compare.py %s /your/path/' % args.get('mode','pre'))
        sys.exit(2)

    outdir = args['outdir']
    try:
        if not os.path.isdir(outdir):
            os.makedirs(outdir)
        set_permissions(outdir)
    except OSError:
        set_permissions(outdir)

    ts    = time.strftime('%Y%m%d_%H%M%S')
    mode  = args['mode']
    thr   = args['threshold']

    print('  Mode      : %s%s%s' % (CYN, mode.upper(), RST))
    print('  Input dir : %s%s%s' % (indir, ' %s(default)%s' % (DIM, RST) if using_default else '', ''))
    print('  Output dir: %s' % outdir)
    if mode == 'compare':
        print('  Pattern threshold: %d%%' % thr)
    print()

    pre_data     = None
    post_data    = None
    compare_data = None
    fleet_wide   = set()
    pattern_det  = {}

    if mode == 'pre':
        pre_data, _ = process_prepost('pre', indir, outdir, ts)
    elif mode == 'post':
        post_data, _ = process_prepost('post', indir, outdir, ts)
    elif mode == 'compare':
        compare_data, fleet_wide, pattern_det, _, _ = process_compare(
            indir, outdir, ts, thr)

    # Build HTML
    html_path = os.path.join(outdir, 'consolidated_%s_%s.html' % (mode, ts))
    _log('Building HTML report...')
    ok = build_html_report(
        mode=mode,
        pre_data=pre_data, post_data=post_data, compare_data=compare_data,
        fleet_wide=fleet_wide, pattern_details=pattern_det,
        ts=ts, threshold_pct=thr,
        html_path=html_path)
    if ok:
        _ok('HTML: %s' % html_path)

    print()
    print('%s%s[DONE]%s  All outputs written to %s' % (GRN, BOLD, RST, outdir))
    print()


if __name__ == '__main__':
    main()


