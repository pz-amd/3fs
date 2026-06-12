#! /usr/bin/env bash

#this script should be run on the meta node

#check if NUM_OF_STORAGE_NODES is set
if [ -z "$NUM_OF_STORAGE_NODES" ]; then
    echo "NUM_OF_STORAGE_NODES is not set"
    exit 1
fi

if [ -z "$BEGIN_NODE_ID" ]; then
    echo "BEGIN_NODE_ID is not set"
    exit 1
fi

if [ -z "$END_NODE_ID" ]; then
    echo "END_NODE_ID is not set"
    exit 1
fi

if [ -z "$CLUSTER_ID" ]; then
    echo "CLUSTER_ID is not set"
    exit 1
fi

if [ -z "$NUM_DISKS_PER_NODE" ]; then
    echo "NUM_DISKS_PER_NODE is not set"
    exit 1
fi


#set REPLICATION_FACTOR to 3 if not set
REPLICATION_FACTOR="${REPLICATION_FACTOR:-3}"
MIN_TARGETS_PER_DISK="${MIN_TARGETS_PER_DISK:-6}"
NUM_TARGETS_PER_DISK="${NUM_TARGETS_PER_DISK:-6}"
CHAIN_TABLE_ID="${CHAIN_TABLE_ID:-1}"
TARGET_ID_PREFIX="${TARGET_ID_PREFIX:-1}"
CHAIN_ID_PREFIX="${CHAIN_ID_PREFIX:-9}"

if [ -z "$TARGET_ID_PREFIX" ]; then
    echo "TARGET_ID_PREFIX is not set"
    exit 1
fi


#first generate the admin token
echo "Generating admin token"
TOKEN=$(/opt/3fs/bin/3fs_admin.sh \
  "user-add --root --admin 0 root" \
  | awk '/^Token/ { sub(/^Token[[:space:]]+/, ""); sub(/\(Expired.*/, ""); print }')

echo "$TOKEN" > /opt/3fs/conf/token.txt

apt install -y python3-pip
pip3 install -r /opt/3fs/deploy/data_placement/requirements.txt

echo "================================================"
echo "Generating data placement model"
python3 /opt/3fs/deploy/data_placement/src/model/data_placement.py -ql -relax -type CR \
--num_nodes $NUM_OF_STORAGE_NODES --replication_factor $REPLICATION_FACTOR \
--min_targets_per_disk $MIN_TARGETS_PER_DISK --output_path=/opt/3fs/deploy/data_placement/output

PICKLE_FILE=$(realpath /opt/3fs/deploy/data_placement/output/*/incidence_matrix.pickle)
#check if PICKLE_FILE exists
if [ ! -f "$PICKLE_FILE" ]; then
    echo "PICKLE_FILE does not exist"
    exit 1
fi

echo "================================================"
echo "Generating chain table"
python3 /opt/3fs/deploy/data_placement/src/setup/gen_chain_table.py \
--chain_table_type CR --node_id_begin $BEGIN_NODE_ID --node_id_end $END_NODE_ID \
--num_disks_per_node $NUM_DISKS_PER_NODE --num_targets_per_disk $NUM_TARGETS_PER_DISK \
--target_id_prefix $TARGET_ID_PREFIX --chain_id_prefix $CHAIN_ID_PREFIX \
--incidence_matrix_path $PICKLE_FILE --output_path=/opt/3fs/deploy/data_placement/output

cd /opt/3fs/deploy/data_placement

echo "================================================"
echo "Creating storage target"
#create storage target
/opt/3fs/bin/3fs_admin.sh < output/create_target_cmd.txt


echo "================================================"
echo "Uploading chains and chain table to mgmtd"
/opt/3fs/bin/3fs_admin.sh "upload-chains output/generated_chains.csv"

echo "================================================"
echo "Uploading chain table to mgmtd"
/opt/3fs/bin/3fs_admin.sh "upload-chain-table --desc $CLUSTER_ID $CHAIN_TABLE_ID output/generated_chain_table.csv"

echo "================================================"
echo "Admin token: $TOKEN"
