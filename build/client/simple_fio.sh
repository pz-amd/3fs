#!/usr/bin/env bash
fio --ioengine=external:/opt/3fs/lib/hf3fs_usrbio.so --mountpoint=/mnt/3fs    \
 --rw=read     --bs=1m     --size=10g     --numjobs=4     --filename=/mnt/3fs/fio/test \
 --name=seq-read --time_based=1 --runtime=60 --iodepth=16