(
if [[ "$(hostname -s)" != xr-msi-ex001-425 || "$(id -un)" != xr ]]; then echo '请在 425 的 xr Client 容器执行'; exit 1; fi
python3 - <<'D1_VERIFY_OWNER'
import fcntl, os, re, select, signal, sys
from pathlib import Path

home = Path.home()
root = home / "d1-runs"
known = {"20261128-174641-c2-89po_18t", "20261128-174450-c2-2m4mri97"}
lock = home / ".bright-d1-control.lock"

def unlocked():
    try:
        with lock.open("rb") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except FileNotFoundError:
        return True
    except BlockingIOError:
        return False

def owner(proc):
    if proc.stat().st_uid != os.getuid():
        return None
    owned = False
    evidence = None
    for fd in (proc/"fd").iterdir():
        try:
            dest = Path(os.readlink(fd))
            if dest == lock:
                info = (proc/"fdinfo"/fd.name).read_text()
                owned |= bool(re.search(r"^lock:\s+\d+:\s+FLOCK\s+ADVISORY\s+WRITE\b", info, re.M))
            elif dest.name=="events.jsonl" and dest.parent.parent == root:
                evidence = dest
        except (FileNotFoundError, ProcessLookupError):
            continue
    if not owned:
        return None
    if evidence is None or evidence.parent.name not in known:
        sys.exit("持锁进程与已知两轮记录无法对应，原会话保留。")
    args = (proc/"cmdline").read_bytes().rstrip(b"\0").split(b"\0")
    if len(args)!=4 or args[-2:] != [b"run",b"2"]:
        sys.exit("持锁进程的工单身份不匹配。")
    package = Path(os.fsdecode(args[1]))
    if package.parent != home/".local/share/bright-d1" or not re.fullmatch(r"[0-9a-f]{64}\.pyz",package.name):
        sys.exit("持锁程序路径不匹配。")
    return evidence

def release():
    if unlocked():
        print("D1 锁已释放，准备执行空闲预检。")
        return
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            pid = int(proc.name)
            if proc.stat().st_uid != os.getuid():
                continue
            pidfd = os.pidfd_open(pid)
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        try:
            try:
                evidence = owner(proc)
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
            if evidence is None:
                continue
            print(f"确认旧 D1 Case 2：PID {pid}，记录 {evidence.parent.name}；请求正常退出。",flush=True)
            end_before = evidence.stat().st_size
            waiter = select.poll()
            waiter.register(pidfd,select.POLLIN)
            try:
                signal.pidfd_send_signal(pidfd,signal.SIGTERM)
            except ProcessLookupError:
                pass
            if not waiter.poll(18000):
                sys.exit("旧会话未确认退出，暂停。")
            journal = evidence.read_text(encoding="utf-8")
            with evidence.open("rb") as handle:
                handle.seek(end_before)
                new = handle.read().decode("utf-8")
            if "现场启动本段" in journal and "本段 Client 已退出，收到两次新空闲状态" not in new:
                sys.exit("旧轮曾发动作，尚未取得本次停机回执，暂停。")
            if not unlocked():
                sys.exit("锁仍被占用，暂停。")
            print("旧会话已退出，锁已释放。")
            return
        finally:
            os.close(pidfd)
    if not unlocked():
        sys.exit("未能从当前容器核实锁的持有者，原会话保留。")

release()
D1_VERIFY_OWNER
) && 
(
  set -eu
  umask 077
  dest="$HOME/.local/share/bright-d1"
  mkdir -p "$dest"
  tmp=$(mktemp -d "$dest/.install.XXXXXX")
  trap 'rm -f "$tmp/d1.pyz" "$tmp/d1"; rmdir "$tmp"' EXIT
  base64 -d > "$tmp/d1.pyz" <<'BRIGHT_D1_PACKAGE'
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
BRIGHT_D1_PACKAGE
  printf '%s  %s\n' 'e883ab0866a519bcf0627c0dad6f910fb907eacf20a2c5f727873b9beac800eb' "$tmp/d1.pyz" | sha256sum -c - >/dev/null
  mv -f "$tmp/d1.pyz" "$dest/e883ab0866a519bcf0627c0dad6f910fb907eacf20a2c5f727873b9beac800eb.pyz"
  cat > "$tmp/d1" <<'BRIGHT_D1_EXEC'
#!/usr/bin/env bash
source /opt/xr/bot/setup.bash || exit 1
exec python3 "$HOME/.local/share/bright-d1/e883ab0866a519bcf0627c0dad6f910fb907eacf20a2c5f727873b9beac800eb.pyz" "$@"
BRIGHT_D1_EXEC
  chmod 700 "$tmp/d1"
  mv -f "$tmp/d1" "$dest/d1"
  "$dest/d1" check 1
) && 
"$HOME/.local/share/bright-d1/d1" run 2
