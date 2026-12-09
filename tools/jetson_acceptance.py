"""Isolated Jetson acceptance deployment. Requires paramiko on the workstation."""
import argparse
import hashlib
import os
from pathlib import Path
import posixpath
import sys

import paramiko

ROOT = Path(__file__).resolve().parents[1]
FILES = [
    "ws63_node/run_sle_slam.sh", "ws63_node/change_gateway.py", "ws63_node/fusion_gateway.py",
    "ws63_node/encoder_odometry.py", "ws63_node/dashboard/server.py",
    "ws63_node/dashboard/vision.py", "ws63_node/dashboard/site_station.py",
    "ws63_node/dashboard/index.html", "ws63_node/dashboard/app.js",
    "ws63_node/dashboard/app.css", "ws63_node/dashboard/watch.html",
    "ws63_node/dashboard/watch.js", "ws63_node/dashboard/ros_state.py",
    "ws63_node/dashboard/trace_terminal.py", "ws63_node/dashboard/zones-atlas.example.json",
]


def run(ssh, command):
    _stdin, stdout, stderr = ssh.exec_command(command, timeout=30)
    output = stdout.read().decode("utf-8", "replace")
    error = stderr.read().decode("utf-8", "replace")
    code = stdout.channel.recv_exit_status()
    print("$ " + command + "\n" + output + error)
    if code:
        raise RuntimeError("exit %d" % code)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("inventory", "deploy", "serial-detail", "serial-probe", "start-gateway", "start-capture", "capture-status", "status", "stop", "stop-capture", "probe"))
    parser.add_argument("--host", default="192.168.50.73")
    parser.add_argument("--directory", default="/home/jetson/aisle-acceptance/2026-12-09")
    parser.add_argument("--receiver", default="/dev/serial/by-path/platform-70090000.xusb-usb-0:2.4:1.0-port0")
    args = parser.parse_args()
    password = os.environ.get("JETSON_ACCEPTANCE_PASSWORD")
    if not password:
        raise SystemExit("set JETSON_ACCEPTANCE_PASSWORD in this shell")
    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(args.host, username="jetson", password=password, timeout=8)
    try:
        run(ssh, "hostname; date -Is; ip -br addr; python3 --version; df -h /; free -m; ss -ltnp | head -25")
        run(ssh, "test -f /opt/ros/melodic/setup.bash && test -f /home/jetson/slam_ws/devel/setup.bash && echo ROS_SETUP_PRESENT; ls -l /dev/ws63-contact /dev/serial/by-path/* 2>/dev/null; pgrep -af 'roscore|roslaunch|change_gateway.py|dashboard/server.py' || true")
        if args.action == "inventory":
            return
        remote = args.directory.rstrip("/")
        if args.action == "start-gateway":
            run(ssh, "test -f %s/ws63_node/dashboard/vision.py; ! ss -ltn | grep -q ':18787 '" % remote)
            command = ("nohup python3 %s/ws63_node/dashboard/server.py --host 0.0.0.0 --port 18787 "
                       "--station-port off --station-watch %s/state/watch.json "
                       "--station-log %s/state/confirmations.json --vision-db %s/state/vision.sqlite3 "
                       "--vision-evidence-dir %s/evidence >%s/logs/server.log 2>&1 < /dev/null & echo $! >%s/state/server.pid" %
                       ((remote,) * 7))
            run(ssh, command)
            run(ssh, "sleep 1; cat %s/state/server.pid; ps -p $(cat %s/state/server.pid) -o pid,args; curl -fsS http://127.0.0.1:18787/api/zones; echo; curl -fsS http://127.0.0.1:18787/api/watch" % ((remote,) * 2))
            return
        if args.action == "serial-detail":
            run(ssh, "for p in /dev/ttyUSB* /dev/ttyACM* /dev/ws63-contact /dev/serial/by-id/* /dev/serial/by-path/*; do test -e \"$p\" || continue; printf '\\nPATH %s -> ' \"$p\"; readlink -f \"$p\"; stat -c 'DEV=%%t:%%T MODE=%%A OWNER=%%U GROUP=%%G' \"$p\"; udevadm info --query=property --name=\"$p\" 2>/dev/null | grep -E '^(ID_VENDOR=|ID_MODEL=|ID_SERIAL=|ID_PATH=|ID_USB_DRIVER=)' || true; fuser -v \"$p\" 2>&1 || true; done; echo MAPPING_LAUNCH; grep -E 'serial_port|serial_baudrate' /home/jetson/slam_ws/src/nano_slam/launch/mapping.launch")
            return
        if args.action == "serial-probe":
            run(ssh, "python3 - <<'PY'\nimport glob, os, select, termios, time\nfor path in sorted(set(glob.glob('/dev/ttyUSB*'))):\n    try:\n        fd=os.open(path, os.O_RDWR|os.O_NOCTTY|os.O_NONBLOCK); old=termios.tcgetattr(fd); attrs=termios.tcgetattr(fd); attrs[4]=termios.B115200; attrs[5]=termios.B115200; attrs[3]=0; termios.tcsetattr(fd, termios.TCSANOW, attrs); print('OPEN',path); end=time.time()+1.5; data=b''\n        while time.time()<end:\n            r,_,_=select.select([fd],[],[],.2)\n            if r: data+=os.read(fd,4096)\n        print('BYTES',len(data),'HEX',data[:64].hex(),'ASCII',repr(data[:120])); termios.tcsetattr(fd,termios.TCSANOW,old); os.close(fd)\n    except Exception as e: print('ERROR',path,repr(e))\nPY")
            return
        if args.action == "start-capture":
            run(ssh, "! ss -ltn | grep -q ':11321 '; test -e /dev/ws63-contact; test -e %s" % args.receiver)
            run(ssh, "nohup env WS63_CHANGE_WATCH=1 WS63_RECORD_BAG=0 WS63_WATCH_OUTPUT=%s/state/watch.json WS63_RECEIVER_PORT=%s bash %s/ws63_node/run_sle_slam.sh %s/session/retry >%s/logs/capture-retry.log 2>&1 < /dev/null & echo $! >%s/state/capture-retry.pid" % (remote, args.receiver, remote, remote, remote, remote))
            run(ssh, "sleep 3; ps -p $(cat %s/state/capture-retry.pid) -o pid,args || true; tail -30 %s/logs/capture-retry.log; tail -30 %s/session/retry/gateway.log 2>/dev/null || true" % ((remote,) * 3))
            return
        if args.action == "capture-status":
            run(ssh, "date -Is; ls -l %s/session/retry/watch-ready %s/state/watch.json 2>/dev/null || true; tail -35 %s/logs/capture-retry.log; tail -35 %s/session/retry/gateway.log; tail -20 %s/session/retry/mapping.log 2>/dev/null || true; curl -fsS http://127.0.0.1:18787/api/watch" % ((remote,) * 5))
            return
        if args.action == "status":
            run(ssh, "ss -ltnp | grep -E ':18787|:11321' || true; ps -eo pid,args | grep -E 'aisle-acceptance|roscore|roslaunch' | grep -v grep || true; stat -c '%%y %%s %%n' %s/state/watch.json %s/logs/server.log 2>/dev/null || true; tail -30 %s/logs/server.log 2>/dev/null || true" % ((remote,) * 3))
            return
        if args.action == "probe":
            run(ssh, "curl -fsS http://127.0.0.1:18787/api/zones; echo; curl -fsS http://127.0.0.1:18787/api/watch; echo; ls -l /dev/serial/by-id/* 2>/dev/null || true; lsusb; ls -lh %s/logs/server.log" % remote)
            return
        if args.action == "stop":
            run(ssh, "if test -f %s/state/server.pid; then kill $(cat %s/state/server.pid); fi" % ((remote,) * 2))
            return
        if args.action == "stop-capture":
            run(ssh, "touch %s/session/retry/stop" % remote)
            return
        run(ssh, "mkdir -p %s/ws63_node/dashboard %s/session %s/state %s/logs %s/evidence" % ((remote,) * 5))
        sftp = ssh.open_sftp()
        try:
            for name in FILES:
                local = ROOT / name
                target = posixpath.join(remote, name.replace("\\", "/"))
                with local.open("rb") as source, sftp.open(target, "wb") as output:
                    output.write(source.read())
                if name.endswith(".sh"):
                    sftp.chmod(target, 0o755)
                digest = hashlib.sha256(local.read_bytes()).hexdigest()
                print("UPLOADED", name, digest)
        finally:
            sftp.close()
        run(ssh, "sha256sum %s/ws63_node/dashboard/server.py %s/ws63_node/dashboard/vision.py %s/ws63_node/dashboard/site_station.py %s/ws63_node/run_sle_slam.sh" % ((remote,) * 4))
        run(ssh, "python3 -m py_compile %s/ws63_node/dashboard/server.py %s/ws63_node/dashboard/vision.py %s/ws63_node/dashboard/site_station.py %s/ws63_node/change_gateway.py" % ((remote,) * 4))
        run(ssh, "python3 %s/ws63_node/dashboard/server.py --help | head -35" % remote)
    finally:
        ssh.close()


if __name__ == "__main__":
    main()
