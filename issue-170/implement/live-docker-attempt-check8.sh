#!/bin/bash
# Why the kernel-enforcement probe (tests/_extension_docker.py) cannot be run here.
# Every container this change adds or refuses is created by a real daemon on the
# operator's host, not by this VM: the VM has no CAP_SYS_ADMIN, so nothing can
# mount or unshare, which is what a container needs.
set -u
echo "== the VM's own privileges (root through sudo)"
grep -E "^Cap(Inh|Prm|Eff|Bnd)" /proc/self/status
capsh --print 2>/dev/null | sed -n '1,4p'
echo
echo "== mount namespaces and mounts are refused"
sudo unshare -m true; echo "unshare -m exit=$?"
sudo mkdir -p /tmp/probe-mnt && sudo mount -t tmpfs tmpfs /tmp/probe-mnt; echo "mount exit=$?"
echo
echo "== user namespaces are allowed, but that is not enough"
unshare -Urm true; echo "unshare -Urm exit=$?"
echo
echo "== a real Docker Engine does run here (Ubuntu 24.04 docker.io)"
dockerd --version; dpkg -l docker.io | tail -1
sudo pkill dockerd 2>/dev/null; sleep 1
printf '{"storage-driver":"vfs","iptables":false,"ip6tables":false,"bridge":"none","features":{"containerd-snapshotter":false}}\n' | sudo tee /etc/docker/daemon.json > /dev/null
sudo bash -c 'nohup containerd > /tmp/cd.log 2>&1 & sleep 3; nohup dockerd > /tmp/dockerd.log 2>&1 & sleep 12'
sudo docker info --format 'server={{.ServerVersion}} storage={{.Driver}} cgroup={{.CgroupVersion}}'
echo
echo "== but no image can be unpacked, so no container can ever be created"
sudo docker pull -q ubuntu:24.04 2>&1 | tail -2
sudo mkdir -p /tmp/probe-rootfs && sudo tar -C /tmp/probe-rootfs -cf /tmp/probe-rootfs.tar .
sudo docker import /tmp/probe-rootfs.tar probe:1 2>&1 | tail -2
echo
echo "== dockerd inside a user namespace also cannot be brought up"
echo '   (chown of the API socket fails, then dockerd panics in Shutdown)'
tail -3 /tmp/inner-dockerd.log 2>/dev/null
sudo pkill dockerd 2>/dev/null
echo
echo "so: the read-back is proved against a recorded stand-in daemon in"
echo "tests/test_extension_worker.py, and kernel enforcement stays an operator run of"
echo "tests/_extension_docker.py on a host with Linux cgroups v2 and Docker."
