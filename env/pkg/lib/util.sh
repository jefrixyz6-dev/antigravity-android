#!/data/data/com.agy/files/usr/bin/bash
# util.sh -- shared helpers for pkg.

PKG_VERSION="0.1.0"

: "${PREFIX:?PREFIX must be exported by the AGY shell profile or pkg wrapper}"
PKG_ROOT="${PKG_ROOT:-$PREFIX/var/lib/pkg}"
PKG_DB="$PKG_ROOT/installed"
PKG_CACHE="$PKG_ROOT/cache"
PKG_INDEX="$PKG_ROOT/index"
PKG_ETC="$PREFIX/etc/pkg"

# TLS trust: the overlay ships the bundle at $PREFIX/etc/tls/cert.pem. Termux's
# curl is compiled with a /data/data/com.termux/... default, so point it at ours.
PKG_CERT="$PREFIX/etc/tls/cert.pem"
export SSL_CERT_FILE="$PKG_CERT"
export CURL_CA_BUNDLE="$PKG_CERT"
export OPENSSL_CONF="${OPENSSL_CONF:-$PREFIX/etc/tls/openssl.cnf}"

log()  { printf 'pkg: %s\n' "$*" >&2; }
warn() { printf 'pkg: warn: %s\n' "$*" >&2; }
die()  { printf 'pkg: error: %s\n' "$*" >&2; exit 1; }

ensure_dirs() { mkdir -p "$PKG_DB" "$PKG_CACHE" "$PKG_INDEX" "$PKG_ROOT/tmp"; }

# rewrite_prefix [FILES_OR_DIRS...] -- rewrite legacy /data/data and modern
# /data/user/<id> app-private paths to the active $PREFIX. Every occurrence is
# replaced, not only the shebang, so helper bodies and generated .list files
# work after extraction. Text-only, no symlink traversal, idempotent.
# Accepts file/dir paths as arguments, or list of file paths via stdin (newline
# or null-separated). If no targets are provided or stdin is empty, scans $PREFIX.
rewrite_prefix() {
    local f esc pattern='/data/(data|user/[0-9]+)/[^/]*/files/usr'
    # Escape sed-replacement metacharacters in $PREFIX (never expected, cheap).
    esc="$(printf '%s' "$PREFIX" | sed 's/[\\&@]/\\&/g')"

    local targets=("$@")
    if [ "${#targets[@]}" -eq 0 ]; then
        if [ ! -t 0 ]; then
            # Read targets from stdin
            local item
            while IFS= read -r item; do
                [ -n "$item" ] && targets+=("$item")
            done
        fi
    fi

    # Fall back to $PREFIX if no arguments and stdin was empty
    if [ "${#targets[@]}" -eq 0 ]; then
        targets=("$PREFIX")
    fi

    # Separate existing regular files from directories/other
    local files=() dirs=() t
    for t in "${targets[@]}"; do
        if [ -f "$t" ] && [ ! -L "$t" ]; then
            files+=("$t")
        elif [ -d "$t" ]; then
            dirs+=("$t")
        elif [ -e "$t" ]; then
            # Symlink or special file, skip
            continue
        fi
    done

    # 1. Process explicit regular files directly
    if [ "${#files[@]}" -gt 0 ]; then
        grep -IlZ -E -e "$pattern" -- "${files[@]}" 2>/dev/null \
            | while IFS= read -r -d '' f; do
                sed -i -E "s@$pattern@$esc@g" "$f" 2>/dev/null || true
            done
    fi

    # 2. Process directories recursively
    if [ "${#dirs[@]}" -gt 0 ]; then
        grep -rIlZ -E -e "$pattern" -- "${dirs[@]}" 2>/dev/null \
            | while IFS= read -r -d '' f; do
                sed -i -E "s@$pattern@$esc@g" "$f" 2>/dev/null || true
            done
    fi

    # 3. Patch ELF DT_RUNPATH (/data/data/com.termux/files/usr/lib -> $PREFIX/lib)
    # and bash startup profile/bashrc paths so direct exec works without LD_LIBRARY_PATH.
    rewrite_elf_runpath "${targets[@]}" 2>/dev/null || true
}

rewrite_elf_runpath() {
    local py="$PREFIX/bin/python3"
    [ -x "$py" ] || py="$(command -v python3 2>/dev/null || true)"
    [ -n "$py" ] || return 0
    "$py" - "$PREFIX" "$@" <<'PYEOF'
import os, struct, sys

prefix = sys.argv[1].rstrip("/")
targets = sys.argv[2:]
old_lib = b"/data/data/com.termux/files/usr/lib"
new_lib = (prefix + "/lib").encode()
if len(new_lib) > len(old_lib):
    sys.exit(0)

app_base = os.path.dirname(os.path.dirname(prefix)).encode()
old_app = b"/data/data/com.termux"
bash_repls = []
if len(app_base) <= len(old_app):
    pad_slashes = len(old_app) - len(app_base)
    idx = app_base.rfind(b"/")
    if idx > 0:
        padded_app = app_base[:idx] + b"/" * (pad_slashes + 1) + app_base[idx + 1:]
        if len(padded_app) == len(old_app):
            bash_repls = [
                (old_app + b"/files/usr/etc/profile\x00", padded_app + b"/files/usr/etc/profile\x00"),
                (old_app + b"/files/usr/etc/bash.bashrc\x00", padded_app + b"/files/usr/etc/bash.bashrc\x00"),
            ]

def patch_one(path):
    if os.path.islink(path) or not os.path.isfile(path):
        return
    try:
        with open(path, "rb") as f:
            hdr = f.read(64)
            if len(hdr) < 64 or hdr[:4] != b"\x7fELF" or hdr[4] != 2 or hdr[5] != 1:
                return
            f.seek(0)
            data = bytearray(f.read())
    except Exception:
        return
    e_shoff = struct.unpack_from("<Q", data, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    if e_shoff == 0 or e_shnum == 0 or e_shstrndx >= e_shnum:
        return
    sections = [struct.unpack_from("<IIQQQQIIQQ", data, e_shoff + i * e_shentsize) for i in range(e_shnum)]
    shstr_off = sections[e_shstrndx][4]
    def get_str(tbl_off, idx):
        end = data.find(b"\x00", tbl_off + idx)
        return bytes(data[tbl_off + idx:end]) if end != -1 else b""
    sec_by_name = {get_str(shstr_off, sh[0]).decode("latin1"): sh for sh in sections}
    changed = False
    if ".dynamic" in sec_by_name and ".dynstr" in sec_by_name:
        dyn, dynstr = sec_by_name[".dynamic"], sec_by_name[".dynstr"]
        ds_off = dynstr[4]
        refs, entries = set(), []
        for pos in range(dyn[4], dyn[4] + dyn[5], 16):
            tag, val = struct.unpack_from("<qQ", data, pos)
            if tag == 0:
                break
            if tag in (1, 14, 15, 29):
                refs.add(val)
                if tag in (15, 29):
                    cur = get_str(ds_off, val)
                    if old_lib in cur:
                        entries.append((tag, val, cur))
        if entries:
            if ".dynsym" in sec_by_name:
                sym = sec_by_name[".dynsym"]
                for pos in range(sym[4], sym[4] + sym[5], sym[9]):
                    refs.add(struct.unpack_from("<I", data, pos)[0])
            if ".gnu.version_r" in sec_by_name:
                vr = sec_by_name[".gnu.version_r"]
                pos = vr[4]
                while pos < vr[4] + vr[5]:
                    _, vn_cnt, vn_file, vn_aux, vn_next = struct.unpack_from("<HHIII", data, pos)
                    refs.add(vn_file)
                    apos = pos + vn_aux
                    for _ in range(vn_cnt):
                        _, _, _, vna_name, vna_next = struct.unpack_from("<IHHII", data, apos)
                        refs.add(vna_name)
                        if vna_next == 0:
                            break
                        apos += vna_next
                    if vn_next == 0:
                        break
                    pos += vn_next
            for _, val, cur in entries:
                if any(val < r <= val + len(cur) for r in refs):
                    continue
                parts = []
                for seg in cur.split(b":"):
                    seg2 = seg.replace(old_lib, new_lib)
                    if seg2 not in parts:
                        parts.append(seg2)
                rep = b":".join(parts)
                if len(rep) <= len(cur):
                    data[ds_off + val : ds_off + val + len(cur)] = rep + b"\x00" * (len(cur) - len(rep))
                    changed = True
    if os.path.basename(path) == "bash" and bash_repls:
        for old, new in bash_repls:
            idx = data.find(old)
            if idx != -1:
                data[idx : idx + len(old)] = new
                changed = True
    if changed:
        st = os.stat(path)
        tmp = path + ".agy_rp_tmp"
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, st.st_mode)
        os.replace(tmp, path)

for t in targets:
    if os.path.isdir(t):
        for root, _, fns in os.walk(t):
            for fn in fns:
                patch_one(os.path.join(root, fn))
    else:
        patch_one(t)
PYEOF
}


load_conf() {
    [ -f "$PKG_ETC/repo.conf" ] && . "$PKG_ETC/repo.conf"
    : "${PKG_REPOS:=https://packages.termux.dev/apt/termux-main}"
    : "${PKG_CHANNEL:=stable}"
    : "${PKG_COMPONENT:=main}"
    : "${PKG_ARCH:=aarch64}"
    # data.tar paths are ./data/data/com.<id>/files/usr/... -> 6 components.
    # deb_files strips by component count, not by a hardcoded prefix string.
    : "${PKG_DEB_STRIP:=6}"
}
