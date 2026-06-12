#!/usr/bin/env bash

cd /opt/Mooncake/mooncake-store/tests
python3 parallel_stress_cluster_benchmark.py   --num-procs 8   --num-workers 32   --role prefill   \
--max-requests 32000     --protocol rdma   --device-name bnxt_re0   --local-hostname 10.235.192.92   \
--metadata-server http://127.0.0.1:8055/metadata   --master-server 127.0.0.1:50051   --value-length 4194304   \
--batch-size 1   --wait-time 30 --key-prefix=3fs-bench


python3 parallel_stress_cluster_benchmark.py   --num-procs 8   --num-workers 32   --role decode   \
--max-requests 32000     --protocol rdma   --device-name bnxt_re0   --local-hostname 10.235.192.92   \
--metadata-server http://127.0.0.1:8055/metadata   --master-server 127.0.0.1:50051   --value-length 4194304   \
--batch-size 1   --wait-time 30 --key-prefix=3fs-bench
