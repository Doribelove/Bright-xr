"""Serve the verified field installer and Bailian review from Lenovo106."""
import argparse
import shlex
import sys

from bailian_review import ReviewError, cloud_config, observe_jpegs
from build_field import build
from dual_bridge import make_server
from dual_review import DualReview


def start_command(case, setup_url, digest, endpoint, *, recover=False):
    return (
        f'~/.local/share/bright-d1/d1 check {case} && '
        '(f=$(mktemp) || exit 1; trap \'rm -f "$f"\' EXIT; '
        f'curl --noproxy \'*\' -fsS --connect-timeout 4 --max-time 20 {shlex.quote(setup_url)} -o "$f" && '
        f'printf \'%s  %s\\n\' {shlex.quote(digest)} "$f" | sha256sum -c - && bash "$f") && '
        f'BRIGHT_D1_REVIEW_URL={shlex.quote(endpoint)} ~/.local/share/bright-d1/d1 run {case}'
        + (' --recover' if recover else '')
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", type=int, choices=(4,6))
    parser.add_argument("--recover",action="store_true",help="准备单会话错色、超量纠正")
    args = parser.parse_args()
    cloud_config()
    def factory(case, session, clock):
        return DualReview(case,session,lambda images:observe_jpegs(case,images),clock=clock)
    server, endpoint = make_server(args.case, factory, installer=build())
    with server:
        print(f"106 已准备 D1 Case {args.case} 双路识别。保持此窗口打开，在 425 原终端粘贴下行；输入 start 才会启动。",flush=True)
        print(start_command(args.case,server.setup_url,server.setup_sha256,endpoint,recover=args.recover),flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__=="__main__":
    try:
        main()
    except (ReviewError,OSError) as exc:
        sys.exit(str(exc))
