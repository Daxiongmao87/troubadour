# Which Docker record fields mean "someone asked for it"

The read-back refuses a control the worker never asked for. That is only sound if
a stock daemon records the field empty when nobody asked, and if the field is the
one the daemon actually applies. Both were read from the moby source at master
(`moby/moby`), fetched on this run:

* `api/types/container/hostconfig.go` - the `HostConfig`/`Resources` struct the
  inspect record serialises. The fields this change now refuses on, verbatim:

      CgroupParent         string // Parent cgroup.
      CPURealtimePeriod    int64 `json:"CpuRealtimePeriod"`  // CPU real-time period
      CPURealtimeRuntime   int64 `json:"CpuRealtimeRuntime"` // CPU real-time runtime
      CpusetCpus           string          // CpusetCpus 0-2, 0,1
      CpusetMems           string          // CpusetMems 0-2, 0,1
      MemoryReservation    int64           // Memory soft limit (in bytes)
      Ulimits              []*Ulimit       // List of ulimits to be set in the container
      BlkioWeight          uint16
      BlkioWeightDevice    []*blkiodev.WeightDevice
      BlkioDeviceReadBps   []*blkiodev.ThrottleDevice   (+ WriteBps, ReadIOps, WriteIOps)
      ContainerIDFile string            // File (path) where the containerId is written
      VolumeDriver    string            // Name of the volume driver used to mount volumes
      PortBindings    network.PortMap   // Port mapping between the exposed port and the host
      PublishAllPorts bool
      ExtraHosts      []string
      DNS             []netip.Addr `json:"Dns"`
      DNSOptions      []string     `json:"DnsOptions"`
      DNSSearch       []string     `json:"DnsSearch"`
      Links           []string          // List of links (in the name:alias form)
      Sysctls         map[string]string `json:",omitempty"`
      Annotations     map[string]string `json:",omitempty"`
      Mounts []mount.Mount `json:",omitempty"`   // Mounts specs used by the container

  None of them has a daemon-side default that writes a non-empty value: they carry
  a value only when a create request carried one. `ContainerIDFile` is the daemon
  writing to a host path; `Mounts` is the new-style mount list that
  `--mount type=bind,...` writes, and it is a HostConfig field, so the top-level
  `Mounts` the worker already checks is not the same node in the record (see the
  behaviour evidence, where a host-config bind mount crosses the old read-back
  untouched and the package runs).

* `HostConfig.Cgroup` is `CgroupSpec`, a legacy string type. Grep of moby master
  finds its methods in `hostconfig.go` only - no daemon code reads
  `HostConfig.Cgroup`. The live placement field is `CgroupParent`, applied in
  `daemon/oci_linux.go`:

      if c.HostConfig.CgroupParent != "" {
          parent = c.HostConfig.CgroupParent
      } else if daemonCfg.CgroupParent != "" {
          parent = daemonCfg.CgroupParent
      }
      ...
          cgroupsPath = filepath.Join(parent, c.ID)

  so this change does **not** refuse a non-empty `CgroupParent`: the container id
  is always appended, the container's cgroup holds only that container, and a
  daemon-level `cgroup-parent` (a legitimate delegation setting, e.g. under
  systemd) would otherwise refuse every package on a correctly configured host.
  The declared CPU, memory, swap and process values are what confirm the boundary,
  and they are read back on their own.

* The same reasoning keeps the daemon's own defaults out of the refusal list, and
  the code comment says so: `ShmSize` (64 MiB by default), `OomScoreAdj`,
  `StorageOpt`, and `Runtime`, which a daemon always records (the inspect record
  carries the resolved runtime name, so "empty" is not the unrequested form).
  A daemon *configured to add controls to every container* (`default-ulimits`,
  `init`, `default-annotations`) is a host this dispatcher refuses by name, which
  SECURITY.md and docs/extension-sdk.md now state instead of pretending such a
  record is a private container.

Sources: https://raw.githubusercontent.com/moby/moby/master/api/types/container/hostconfig.go
and https://raw.githubusercontent.com/moby/moby/master/daemon/oci_linux.go
