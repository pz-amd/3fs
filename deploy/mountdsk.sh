#! /bin/bash

# this script is used to mount the disks to the /3fs/storage/data directory

# first zap all the disks
disks="nvme0n1 nvme1n1 nvme2n1 nvme3n1 nvme4n1 nvme5n1 nvme6n1"
for d in $disks; do 
	sudo sgdisk --zap-all /dev/$d
	sudo wipefs -a /dev/$d
done

#get number of disks based on $disks
num_disks=$(echo $disks | wc -w)

#minus 1 from num_disks
num_disks=$((num_disks - 1))

#loop through the disks and mount them
for ((i=0; i<$num_disks; i++)); do
	sudo mkfs.ext4 /dev/nvme${i}n1
	sudo mkdir -p /3fs/storage/data${i}
	sudo mount /dev/nvme${i}n1 /3fs/storage/data${i}
done

for i in {0..$num_disks}; do 
	sudo mkfs.ext4 /dev/nvme${i}n1
	sudo mkdir -p /3fs/storage/data${i}
	sudo mount /dev/nvme${i}n1 /3fs/storage/data${i}
done






