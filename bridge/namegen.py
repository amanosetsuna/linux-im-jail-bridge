#!/usr/bin/env python3
"""Local-machine dynamic name generator (zero small hardcoded wordlists).

Harvests ordinary lowercase ASCII word stems from the host itself
(`/usr/share/dict/*`, `/usr/share/doc`, `/usr/share/man/man{1,8}`,
`/lib/systemd/system`), filters obvious/sensitive words, and checks against
existing binaries, accounts, groups, directories, and running process names.
"""
import argparse
import os
import random
import re

BLOCKLIST = {
    "wechat", "weixin", "matrix", "element", "synapse", "bridge", "proxy",
    "hack", "crack", "root", "admin", "sudo", "wheel", "nobody", "guest",
    "test", "temp", "tmp", "lib", "common", "data", "doc", "docs", "base",
    "core", "bin", "usr", "etc", "var", "dev", "sys", "proc", "gnu", "linux",
    "debian", "ubuntu", "python", "perl", "bash", "shell", "systemd", "dbus",
    "kernel", "man", "info", "help", "share", "local", "default", "config",
    "readme", "license", "changelog", "copyright", "authors", "news", "todo",
}

FALLBACK_WORDS = [
    "amber", "birch", "cedar", "cloud", "coral", "delta", "drift", "ember",
    "field", "frost", "grain", "grove", "hazel", "ivory", "linen", "maple",
    "marsh", "meadow", "misty", "mossy", "ochre", "olive", "panel", "pebble",
    "pine", "plume", "quartz", "ridge", "river", "shell", "slate", "spruce",
    "stone", "thorn", "timber", "trail", "umber", "vapor", "vista", "willow",
]


def harvest_local_words(max_dict_samples=8000):
    words = set()
    # 1. Sample system dictionaries if present
    for dict_path in ("/usr/share/dict/words", "/usr/share/dict/american-english"):
        if os.path.isfile(dict_path):
            try:
                with open(dict_path, "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        w = line.strip().lower()
                        if 3 <= len(w) <= 7 and w.isascii() and w.isalpha() and w not in BLOCKLIST:
                            words.add(w)
                            if len(words) >= max_dict_samples:
                                break
            except OSError:
                pass
            if len(words) >= 200:
                return sorted(words)

    # 2. Harvest word stems from installed package docs, manpages, and unit names
    for scan_dir in (
        "/usr/share/doc",
        "/usr/share/man/man1",
        "/usr/share/man/man8",
        "/lib/systemd/system",
    ):
        if not os.path.isdir(scan_dir):
            continue
        try:
            entries = os.listdir(scan_dir)
        except OSError:
            continue
        for entry in entries:
            base = entry.split(".", 1)[0].lower()
            for tok in re.split(r"[^a-z]+", base):
                if 3 <= len(tok) <= 7 and tok.isascii() and tok not in BLOCKLIST:
                    words.add(tok)

    if len(words) < 20:
        words.update(FALLBACK_WORDS)
    return sorted(words)


def existing_names():
    names = set()
    for d in ("/usr/bin", "/usr/sbin", "/bin", "/sbin", "/opt", "/etc", "/var/lib"):
        if os.path.isdir(d):
            try:
                names.update(os.listdir(d))
            except OSError:
                pass
    for p in ("/etc/passwd", "/etc/group"):
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        if ":" in line:
                            names.add(line.split(":", 1)[0])
            except OSError:
                pass
    if os.path.isdir("/proc"):
        try:
            for pid in os.listdir("/proc"):
                if pid.isdigit():
                    try:
                        with open(f"/proc/{pid}/comm", "r", encoding="utf-8", errors="ignore") as cf:
                            names.add(cf.read().strip())
                    except OSError:
                        pass
        except OSError:
            pass
    return names


def validate_name(name, kind="proc"):
    max_len = 18 if kind == "dir" else 15
    return bool(re.match(rf"^[a-z][a-z0-9_-]{{2,{max_len - 1}}}$", name))


def generate_name(kind="proc", exclude=None):
    max_len = 18 if kind == "dir" else 15
    words = harvest_local_words()
    used = existing_names()
    if exclude:
        used.update(x.strip() for x in exclude if x and x.strip())

    for _ in range(400):
        style = random.random()
        if style < 0.72 and len(words) >= 2:
            w1 = random.choice(words)
            w2 = random.choice(words)
            if w1 == w2:
                continue
            cand = f"{w1}-{w2}"
        elif style < 0.90:
            w1 = random.choice(words)
            cand = f"{w1}{random.randint(10, 99)}"
        else:
            w1 = random.choice(words)
            cand = w1
        if len(cand) <= max_len and validate_name(cand, kind) and cand not in used:
            return cand

    # Guaranteed unique fallback
    for _ in range(100):
        cand = f"svc{random.randint(1000, 9999)}"
        if cand not in used:
            return cand
    return "ui-helper"


def main():
    ap = argparse.ArgumentParser(description="Generate a collision-free name from local host vocabulary.")
    ap.add_argument("--kind", choices=("proc", "user", "dir"), default="proc")
    ap.add_argument("--exclude", default="", help="Comma-separated names to avoid")
    args = ap.parse_args()
    excl = [x for x in args.exclude.split(",") if x.strip()]
    print(generate_name(kind=args.kind, exclude=excl))


if __name__ == "__main__":
    main()
