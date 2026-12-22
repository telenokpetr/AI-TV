#!/bin/sh
set -eu
set -- /dev/dri/renderD*
test -r "$1"
ffmpeg -hide_banner -hwaccels
ffmpeg -hide_banner -encoders | grep h264_qsv
ffmpeg -v error -y -re -f lavfi -i testsrc2=size=1280x720:rate=25 -t 3 -c:v h264_qsv -q:v 23 -f mpegts /tmp/qsv-check.ts
test -s /tmp/qsv-check.ts
rm /tmp/qsv-check.ts
echo "QSV encode OK"
