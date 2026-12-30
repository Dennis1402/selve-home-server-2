#!/bin/sh
# Run all tests in six parts at the same time. The tests use fixed ports, so each part
# gets its own network. Needs Linux and .venv, see setup.sh.
set -u
cd "$(dirname "$0")/.."
python="$PWD/.venv/bin/python"
logs=$(mktemp -d)
# Turns on the loopback device (SIOCSIFFLAGS) and makes it the default route (SIOCADDRT),
# because the change notices use multicast
loopback='import ctypes, fcntl, socket, struct
sock = socket.socket()
fcntl.ioctl(sock, 0x8914, struct.pack("16sH14x", b"lo", 0x1041))
any_address = struct.pack("H14x", socket.AF_INET)
device = ctypes.create_string_buffer(b"lo")
route = struct.pack("@L16s16s16sHhLPhPLLH", 0, any_address, any_address, any_address,
    1, 0, 0, 0, 0, ctypes.addressof(device), 0, 0, 0)
fcntl.ioctl(sock, 0x890B, route)'
for part in 0 1 2 3 4 5; do
    files=$(ls tests/test_*.py tests/ha/test_*.py | awk "NR % 6 == $part")
    # shellcheck disable=SC2086
    unshare --map-root-user --net sh -c \
        '"$0" -c "$1" && shift && exec "$0" -m pytest -q -p no:cacheprovider "$@"' \
        "$python" "$loopback" $files >"$logs/$part" 2>&1 &
    pids="${pids:-} $!"
done
result=0
for pid in $pids; do
    wait "$pid" || result=1
done
grep -hE "^(FAILED|ERROR) |[0-9]+ (passed|failed|error)" "$logs"/* | cut -c1-300
echo "Complete logs: $logs"
[ "$result" = 0 ] && echo "All parts passed" || echo "FAILED"
exit $result
