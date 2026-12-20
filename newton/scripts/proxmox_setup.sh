#!/usr/bin/env bash
qm create 100 --name alfred-core --memory 307200 --balloon 0 --cpu host \
  --sockets 2 --cores 32 --numa 1 --hugepages 1024 --ostype l26 \
  --net0 virtio,bridge=vmbr0 --scsihw virtio-scsi-single \
  --scsi0 local-lvm:200,iothread=1,discard=on
