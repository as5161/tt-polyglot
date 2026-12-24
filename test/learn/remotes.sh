#!/bin/sh
# remotes.sh DIR: what remotes.py needs.  DIR/irdb: the recordings, Flipper-IRDB (CC0), without the files
# that were converted from other databases.  DIR/irread: the judge, IRremoteESP8266 (LGPL 2.1) built for a
# PC the way its own unit tests build it.
set -e
H=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$1" && cd "$1"

fetch() {                                         # directory, repository, commit, what to check out
    [ -d "$1" ] && return
    git init -q "$1.part"
    git -C "$1.part" fetch -q --depth 1 --filter=blob:none "https://github.com/$2" "$3"
    dir=$1.part; commit=$3; shift 3
    git -C "$dir" sparse-checkout set --no-cone "$@"
    git -C "$dir" checkout -q "$commit"
    mv "$dir" "${dir%.part}"
}
fetch irdb Lucaslhm/Flipper-IRDB 677dcea60a8bcfb4071062bbb6bf518768505628 '/*' '!/_Converted_/'
fetch irlib crankyoldgit/IRremoteESP8266 1e2f0f3ef0a93cbf2a8ddb2e95130f8f4c584b3f /src/ /test/IRsend_test.h /test/IRrecv_test.h

mkdir -p obj
F="-std=gnu++11 -O1 -w -DUNIT_TEST -D_IR_LOCALE_=en-AU -Iirlib/src -Iirlib/test"
ls irlib/src/ir_*.cpp irlib/src/IR*.cpp | xargs -P "$(nproc)" -I{} sh -c "o=obj/\$(basename {} .cpp).o; [ -f \$o ] || g++ $F -c {} -o \$o"
g++ $F "$H/irread.cpp" obj/*.o -o irread
