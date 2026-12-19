#!/usr/bin/env python3
"""Build and optimize bootstrap.tar.gz from bootstrap-aarch64.zip.

Unpacks bootstrap-aarch64.zip, strips non-essential documentation/man pages,
updates SYMLINKS.txt, applies symlinks and packs a clean bootstrap.tar.gz.
"""

import argparse
import io
import os
import shutil
import struct
import sys
import tarfile
import tempfile
import zipfile

TRIM_PREFIXES = (
    "share/man/",
    "share/doc/",
    "share/info/",
    "libexec/installed-tests/",
)

TERMUX_LIB_RUNPATH = b"/data/data/com.termux/files/usr/lib"
AGY_FALLBACK_LIB = b"/data/user/0/com.agy/files/usr/lib"
BASH_RODATA_REPLS = (
    (b"/data/data/com.termux/files/usr/etc/profile\x00", b"/data/user/0//com.agy/files/usr/etc/profile\x00"),
    (b"/data/data/com.termux/files/usr/etc/bash.bashrc\x00", b"/data/user/0//com.agy/files/usr/etc/bash.bashrc\x00"),
)


def _patch_single_elf(path, rel_path):
    if os.path.islink(path) or not os.path.isfile(path):
        return False
    try:
        with open(path, "rb") as f:
            hdr = f.read(64)
            if len(hdr) < 64 or hdr[:4] != b"\x7fELF" or hdr[4] != 2 or hdr[5] != 1:
                return False
            f.seek(0)
            data = bytearray(f.read())
    except OSError:
        return False

    e_shoff = struct.unpack_from("<Q", data, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    if e_shoff == 0 or e_shnum == 0 or e_shstrndx >= e_shnum:
        return False
    sections = [struct.unpack_from("<IIQQQQIIQQ", data, e_shoff + i * e_shentsize) for i in range(e_shnum)]
    shstr_off = sections[e_shstrndx][4]

    def get_str(tbl_off, idx):
        end = data.find(b"\x00", tbl_off + idx)
        return bytes(data[tbl_off + idx:end]) if end != -1 else b""

    sec_by_name = {get_str(shstr_off, sh[0]).decode("latin1"): sh for sh in sections}
    changed = False

    norm = rel_path.replace("\\", "/").lstrip("./")
    parts = norm.split("/")
    if len(parts) == 2 and parts[0] == "bin":
        target_lib = b"$ORIGIN/../lib"
    elif len(parts) == 2 and parts[0] == "lib":
        target_lib = b"$ORIGIN"
    else:
        target_lib = AGY_FALLBACK_LIB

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
                    if TERMUX_LIB_RUNPATH in cur:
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
                new_segs = []
                for seg in cur.split(b":"):
                    s2 = seg.replace(TERMUX_LIB_RUNPATH, target_lib)
                    if s2 not in new_segs:
                        new_segs.append(s2)
                rep = b":".join(new_segs)
                if len(rep) <= len(cur):
                    data[ds_off + val:ds_off + val + len(cur)] = rep + b"\x00" * (len(cur) - len(rep))
                    changed = True

    if norm == "bin/bash":
        for old, new in BASH_RODATA_REPLS:
            idx = data.find(old)
            if idx != -1:
                data[idx:idx + len(old)] = new
                changed = True

    if changed:
        with open(path, "wb") as f:
            f.write(data)
    return changed


def patch_bootstrap_elfs(dest):
    patched = 0
    for root, _, files in os.walk(dest):
        for fn in files:
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, dest)
            if _patch_single_elf(full, rel):
                patched += 1
    return patched


def read_ar_members(deb_path):
    members = {}
    with open(deb_path, "rb") as f:
        magic = f.read(8)
        if magic != b"!<arch>\n":
            raise ValueError(f"Not a valid deb (ar) archive: {deb_path}")
        while True:
            hdr = f.read(60)
            if len(hdr) < 60:
                break
            name = hdr[:16].decode("ascii").strip().rstrip("/")
            size = int(hdr[48:58].decode("ascii").strip())
            data = f.read(size)
            if size % 2 == 1:
                f.read(1)
            members[name] = data
    return members


def extract_deb_into_bootstrap(deb_path, dest, trim, new_sl_lines):
    if not os.path.isfile(deb_path):
        raise FileNotFoundError(f"Extra deb file not found: {deb_path}")

    print(f"[pack_bootstrap] Ingesting extra package: {deb_path}")
    members = read_ar_members(deb_path)
    control_key = next((k for k in members if k.startswith("control.tar")), None)
    if not control_key:
        raise ValueError(f"control.tar missing in {deb_path}")

    ctrl_fields = {}
    with tarfile.open(fileobj=io.BytesIO(members[control_key]), mode="r:*") as tar:
        cf = tar.extractfile("./control" if "./control" in tar.getnames() else "control")
        for line in cf.read().decode("utf-8", errors="replace").splitlines():
            if ":" in line and not line.startswith(" "):
                k, v = line.split(":", 1)
                ctrl_fields[k.strip()] = v.strip()

    pkg_name = ctrl_fields.get("Package")
    version = ctrl_fields.get("Version")
    arch = ctrl_fields.get("Architecture", "aarch64")
    if not pkg_name or not version:
        raise ValueError(f"Invalid control fields in {deb_path}: {ctrl_fields}")

    data_key = next((k for k in members if k.startswith("data.tar")), None)
    if not data_key:
        raise ValueError(f"data.tar missing in {deb_path}")

    installed_files = []
    added_files = 0
    added_links = 0
    pruned_files = 0

    with tarfile.open(fileobj=io.BytesIO(members[data_key]), mode="r:*") as tar:
        for m in tar.getmembers():
            parts = m.name.lstrip("./").split("/")
            if "usr" not in parts:
                continue
            idx = parts.index("usr")
            rel_name = "/".join(parts[idx + 1:])
            if not rel_name:
                continue

            if trim and rel_name.startswith(TRIM_PREFIXES):
                pruned_files += 1
                continue

            target_path = os.path.normpath(os.path.join(dest, rel_name))
            if not target_path.startswith(dest + os.sep):
                continue

            if m.isdir():
                os.makedirs(target_path, exist_ok=True)
            elif m.issym():
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                if os.path.lexists(target_path):
                    os.unlink(target_path)
                os.symlink(m.linkname, target_path)
                new_sl_lines.append(f"{m.linkname}←./{rel_name}")
                installed_files.append(rel_name)
                added_links += 1
            elif m.isfile():
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                with tar.extractfile(m) as src, open(target_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                mode = m.mode & 0o7777
                if mode:
                    os.chmod(target_path, mode)
                installed_files.append(rel_name)
                added_files += 1

    # Update var/lib/dpkg/status
    dpkg_status = os.path.join(dest, "var", "lib", "dpkg", "status")
    os.makedirs(os.path.dirname(dpkg_status), exist_ok=True)
    status_content = ""
    if os.path.isfile(dpkg_status):
        with open(dpkg_status, "r", encoding="utf-8", errors="replace") as f:
            status_content = f.read()

    if f"Package: {pkg_name}\n" not in status_content:
        stanza = (
            f"Package: {pkg_name}\n"
            f"Status: install ok installed\n"
            f"Priority: optional\n"
            f"Section: {ctrl_fields.get('Section', 'vcs')}\n"
            f"Installed-Size: {ctrl_fields.get('Installed-Size', '0')}\n"
            f"Maintainer: {ctrl_fields.get('Maintainer', 'Antigravity')}\n"
            f"Architecture: {arch}\n"
            f"Version: {version}\n"
            f"Depends: {ctrl_fields.get('Depends', '')}\n"
            f"Description: {ctrl_fields.get('Description', pkg_name)}\n\n"
        )
        with open(dpkg_status, "a", encoding="utf-8") as f:
            f.write(stanza)

    # Update var/lib/pkg/installed
    pkg_installed_dir = os.path.join(dest, "var", "lib", "pkg", "installed")
    os.makedirs(pkg_installed_dir, exist_ok=True)
    meta_path = os.path.join(pkg_installed_dir, f"{pkg_name}.meta")
    with open(meta_path, "w", encoding="utf-8") as f:
        f.write(f"name={pkg_name}\nversion={version}\narch={arch}\n")

    files_path = os.path.join(pkg_installed_dir, f"{pkg_name}.files")
    with open(files_path, "w", encoding="utf-8") as f:
        f.write("\n".join(sorted(installed_files)) + "\n")

    print(f"[pack_bootstrap] Ingested {pkg_name} {version}: {added_files} files, {added_links} symlinks (pruned {pruned_files} doc files)")


def pack_bootstrap(zip_path, out_tar_gz, trim=True, extra_debs=None):
    if not os.path.isfile(zip_path):
        raise FileNotFoundError(f"Input zip not found: {zip_path}")

    tmp = tempfile.mkdtemp(prefix="bootstrap_build_")
    try:
        dest = os.path.abspath(tmp)
        total_files = 0
        pruned_files = 0
        pruned_bytes = 0

        with zipfile.ZipFile(zip_path, "r") as z:
            sl_raw = z.read("SYMLINKS.txt").decode("utf-8", errors="replace")

            for info in z.infolist():
                name = info.filename.lstrip("./")
                if not name or name.endswith("/"):
                    continue
                if name == "SYMLINKS.txt":
                    continue

                total_files += 1
                if trim and name.startswith(TRIM_PREFIXES):
                    pruned_files += 1
                    pruned_bytes += info.file_size
                    continue

                target_file = os.path.normpath(os.path.join(dest, name))
                if not target_file.startswith(dest + os.sep):
                    continue

                os.makedirs(os.path.dirname(target_file), exist_ok=True)
                with z.open(info) as src, open(target_file, "wb") as dst:
                    shutil.copyfileobj(src, dst)

                mode = (info.external_attr >> 16) & 0o7777
                if mode:
                    os.chmod(target_file, mode)

        # Process symlinks
        new_sl_lines = []
        total_links = 0
        pruned_links = 0

        for line in sl_raw.splitlines():
            if "←" not in line:
                continue
            target, link_name = line.split("←", 1)
            rel_name = link_name.lstrip("./")
            total_links += 1

            if trim and rel_name.startswith(TRIM_PREFIXES):
                pruned_links += 1
                continue

            link_path = os.path.normpath(os.path.join(dest, rel_name))
            if not link_path.startswith(dest + os.sep):
                continue

            os.makedirs(os.path.dirname(link_path), exist_ok=True)
            if os.path.lexists(link_path):
                os.unlink(link_path)
            os.symlink(target, link_path)
            new_sl_lines.append(f"{target}←{link_name}")

        # Ingest extra deb packages if provided
        if extra_debs:
            for deb in extra_debs:
                extract_deb_into_bootstrap(deb, dest, trim, new_sl_lines)

        # Patch Termux ELF DT_RUNPATH ($ORIGIN/../lib for bin/*, $ORIGIN for lib/*)
        # and bash startup profile/bashrc paths so bionic binaries link even without LD_LIBRARY_PATH.
        patched_elfs = patch_bootstrap_elfs(dest)
        print(f"[pack_bootstrap] Patched {patched_elfs} ELF binaries (DT_RUNPATH / bash startup paths)")

        # Write clean SYMLINKS.txt
        sl_out_path = os.path.join(dest, "SYMLINKS.txt")
        with open(sl_out_path, "w", encoding="utf-8") as f:
            f.write("\n".join(new_sl_lines) + "\n")

        print(f"[pack_bootstrap] Extracted: {total_files - pruned_files} base files "
              f"(pruned {pruned_files} doc/man files, ~{pruned_bytes / (1024 * 1024):.2f} MB)")
        print(f"[pack_bootstrap] Symlinks: {len(new_sl_lines)} total preserved")

        # Create tar.gz archive (GNU format for full compatibility with Toybox tar & Java TarExtractor)
        os.makedirs(os.path.dirname(os.path.abspath(out_tar_gz)), exist_ok=True)
        tmp_tar = out_tar_gz + ".tmp"
        if os.path.exists(tmp_tar):
            os.unlink(tmp_tar)

        with tarfile.open(tmp_tar, "w:gz", compresslevel=9, format=tarfile.GNU_FORMAT) as tar:
            tar.add(dest, arcname=".")

        os.replace(tmp_tar, out_tar_gz)
        out_size_mb = os.path.getsize(out_tar_gz) / (1024 * 1024)
        print(f"[pack_bootstrap] Successfully wrote: {out_tar_gz} ({out_size_mb:.2f} MB)")

    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description="Pack & trim bootstrap archive")
    parser.add_argument("--zip", required=True, help="Path to bootstrap-aarch64.zip")
    parser.add_argument("--out", required=True, help="Path to output bootstrap.tar.gz")
    parser.add_argument("--no-trim", action="store_true", help="Do not prune doc/man files")
    parser.add_argument("--extra-deb", action="append", default=[], help="Extra deb packages to bundle into bootstrap")
    args = parser.parse_args()

    pack_bootstrap(args.zip, args.out, trim=not args.no_trim, extra_debs=args.extra_deb)


if __name__ == "__main__":
    main()
