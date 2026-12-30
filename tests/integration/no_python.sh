#!/usr/bin/env bash
# Fresh Linux root with an explicit executable inventory. No host home or Python CLI.
set -euo pipefail
cd "$(dirname "$0")/../.."
compiler=$(realpath "${ARTHAC:-$(command -v arthac)}")
stdlib=$(realpath "${ARTHA_STDLIB:-../torsu/stdlib}")
args=(--unshare-all --die-with-parent --clearenv --setenv HOME /work --setenv PATH /usr/bin
      --proc /proc --dev /dev --tmpfs /tmp --dir /work --dir /usr/bin --dir /etc
      --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64
      --ro-bind /usr/lib /usr/lib --ro-bind /usr/include /usr/include --ro-bind /usr/share /usr/share
      --ro-bind /etc/ld.so.cache /etc/ld.so.cache --ro-bind "$compiler" /usr/bin/arthac
      --ro-bind "$stdlib" /usr/stdlib --setenv ARTHA_STDLIB /usr/stdlib
      --ro-bind "$PWD/native" /work/native --ro-bind "$PWD/Makefile" /work/Makefile
      --ro-bind "$PWD/examples/showcase" /work/showcase-src --chdir /work)
for part in assets data security shield live web ui toolchain inspector; do
    args+=(--ro-bind "$PWD/src/$part" "/work/src/$part")
done
for bin in bash sh make mkdir ar clang ld ld.mold mold pkg-config install ln cp readelf ldconfig uname sleep; do
    args+=(--ro-bind "$(realpath "$(command -v "$bin")")" "/usr/bin/$bin")
done
bwrap "${args[@]}" bash -euc '
    ! command -v python
    ! command -v python3
    make install check-deps PREFIX=/work/install
    export PATH=/work/install/bin:$PATH
    mkdir projects
    cd projects
    for t in static fullstack ui; do
        aurora new "$t" --template "$t"
        aurora build "$t"
    done
    cp -r ../showcase-src showcase
    aurora contracts check showcase
    aurora live check showcase
    aurora build showcase --web
    aurora package fullstack --out delivery
    cd delivery
    AURORA_PORT=18721 ./fullstack &
    pid=$!
    trap "kill $pid 2>/dev/null || true" EXIT
    sleep .3
    exec 3<>/dev/tcp/127.0.0.1/18721
    printf "GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n" >&3
    read -r first <&3
    [[ $first == *"200 OK"* ]]
    kill -TERM "$pid"
    wait "$pid"
    trap - EXIT
    echo "PASS: clean install, scaffolds, showcase, release package and HTTP without Python"
'
