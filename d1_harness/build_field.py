"""Build a pasteable 425 setup from exactly the runtime files, with an integrity check."""

import base64
from hashlib import sha256
import io
from pathlib import Path
import textwrap
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

root = Path(__file__).resolve().parent


def build():
    buf = io.BytesIO()
    with ZipFile(buf,"w") as archive:
        for name in ("__main__.py","field.py","work_order.py","rsi_vision.py","case3_counts.py",
                     "case3_wrist.py","case3_wrist_bowls.py","case3_placement.py","official_d1.json",
                     "dual_bridge.py","dual_review.py","delivery_recovery.py","return_surface.py","transfer_witness.py"):
            archive.writestr(ZipInfo(name), (root/name).read_bytes(), compress_type=ZIP_DEFLATED)
    data = buf.getvalue()
    digest = sha256(data).hexdigest()
    start = """# Paste into the 425 Client Bash console. Install locally, then run read-only check.
(
  set -eu
  umask 077
  dest="$HOME/.local/share/bright-d1"
  mkdir -p "$dest"
  tmp=$(mktemp -d "$dest/.install.XXXXXX")
  trap 'rm -f "$tmp/d1.pyz" "$tmp/d1"; rmdir "$tmp"' EXIT
  base64 -d > "$tmp/d1.pyz" <<'BRIGHT_D1_PACKAGE'
"""
    end = """
BRIGHT_D1_PACKAGE
  printf '%s  %s\\n' 'DIGEST' "$tmp/d1.pyz" | sha256sum -c - >/dev/null
  mv -f "$tmp/d1.pyz" "$dest/DIGEST.pyz"
  cat > "$tmp/d1" <<'BRIGHT_D1_EXEC'
#!/usr/bin/env bash
source /opt/xr/bot/setup.bash || exit 1
exec python3 "$HOME/.local/share/bright-d1/DIGEST.pyz" "$@"
BRIGHT_D1_EXEC
  chmod 700 "$tmp/d1"
  mv -f "$tmp/d1" "$dest/d1"
  "$dest/d1" check 1
)
"""
    output = root/"425-准备D1.bash"
    output.write_bytes((start+"\n".join(textwrap.wrap(base64.b64encode(data).decode(),76))+
                        end.replace("DIGEST",digest)).encode("ascii"))
    return output


if __name__=="__main__":
    print(build())
