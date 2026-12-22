"""Additional demo SOPs for the WinOps AI knowledge base.

Each entry mirrors the structure used in ``seed_sops.SAMPLE_SOPS``. Markdown
bodies are raw strings so Windows paths and registry keys keep single
backslashes exactly as an operator would type them.
"""

DEMO_SOPS: list[dict] = [
    {
        "title": "Low Logical Disk Free Space – Safe Cleanup SOP",
        "category": "Disk",
        "os_scope": "Windows Server 2016/2019/2022",
        "content_markdown": r"""## Symptoms
Monitoring raises a Logical Disk Free Space alert (e.g. below 10% or 5 GB) on `C:` or a data volume. Applications may fail to write logs, Windows Update may fail and services can stop unexpectedly.

## Step 1: Read-Only Diagnostic Checks
1. Confirm current free space per volume (`Read-Only`):
```powershell
Get-Volume | Where-Object DriveLetter | Select-Object DriveLetter, FileSystemLabel, @{n='SizeGB';e={[math]::Round($_.Size/1GB,1)}}, @{n='FreeGB';e={[math]::Round($_.SizeRemaining/1GB,1)}}
```
2. Find the top-level folders consuming the most space (`Read-Only`, may take several minutes on large volumes):
```powershell
Get-ChildItem C:\ -Directory -Force -ErrorAction SilentlyContinue | ForEach-Object { [pscustomobject]@{ Folder = $_.FullName; SizeGB = [math]::Round((Get-ChildItem $_.FullName -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum/1GB,2) } } | Sort-Object SizeGB -Descending | Select-Object -First 10
```
3. List the largest individual files (`Read-Only`):
```powershell
Get-ChildItem C:\ -Recurse -File -Force -ErrorAction SilentlyContinue | Sort-Object Length -Descending | Select-Object -First 20 FullName, @{n='SizeMB';e={[math]::Round($_.Length/1MB)}}, LastWriteTime
```
4. Check the common culprits (`Read-Only`): `C:\inetpub\logs\LogFiles` (IIS logs), application debug/trace log folders, `C:\Windows\SoftwareDistribution\Download`, `C:\Windows\Logs\CBS`, SQL Server `.ldf` transaction logs, `C:\Windows\System32\CertLog` (CA database/logs) and stale profiles under `C:\Users`.

## Step 2: Remediation Steps
**Safe to clean (with a change/incident reference):**
1. Remove IIS logs older than the retention period, e.g. 30 days (`Modifies State` — deleted logs are not recoverable; confirm no audit/retention requirement first):
```powershell
Get-ChildItem C:\inetpub\logs\LogFiles -Recurse -Filter *.log | Where-Object LastWriteTime -lt (Get-Date).AddDays(-30) | Remove-Item -WhatIf
```
Re-run without `-WhatIf` once the list has been reviewed.
2. Clear the Windows Update download cache (`Modifies State` — pending downloads are re-fetched; do not run while updates are installing):
```powershell
Stop-Service wuauserv, bits -Force
Remove-Item C:\Windows\SoftwareDistribution\Download\* -Recurse -Force
Start-Service bits, wuauserv
```
3. Clean up superseded component store versions (`Modifies State` — superseded updates can no longer be uninstalled):
```powershell
Dism.exe /Online /Cleanup-Image /StartComponentCleanup
```
4. Remove archived CBS `.cab`/`.log` files older than 30 days from `C:\Windows\Logs\CBS` (`Modifies State` — leave the current `CBS.log` in place).

**Needs an owner before touching:**
- Application debug logs: confirm with the application owner whether verbose logging can be disabled or archived.
- Stale user profiles: remove via *System Properties > User Profiles* or `Remove-CimInstance` on `Win32_UserProfile` only after the user/owner confirms; never delete `C:\Users\<name>` folders directly.

**Never do:**
- Never delete files from `C:\Windows\System32\CertLog` — this is the Certificate Authority database and its logs; engage the PKI team (logs are truncated by a CA backup).
- Never delete or move SQL Server `.ldf` files directly — the database will go suspect. Engage the DBA to take a log backup and, if agreed, `DBCC SHRINKFILE`.

## Escalation
If free space cannot be recovered above threshold, raise a request with the virtualisation/storage team to extend the volume, attaching the top-consumers output.
""",
    },
    {
        "title": "Storage I/O Retry Warnings (Event ID 153 / 129) SOP",
        "category": "Disk",
        "os_scope": "Windows Server 2016/2019/2022",
        "content_markdown": r"""## Symptoms
The System event log shows `Event ID 153` (source `disk`: "The IO operation at logical block address ... was retried") and/or `Event ID 129` (source `storport`, `iScsiPrt`, `storvsc` or a vendor miniport: "Reset to device ... was issued"). Applications may report slow I/O, SQL may log 15-second I/O warnings (833) and VMs may pause.

**Meaning:** 153 indicates an I/O request timed out and Windows retried it successfully. 129 indicates the storage driver reset the device/path after a timeout. Both point to latency or path loss *below* the OS (HBA, SAN, iSCSI network or hypervisor storage), not a Windows fault.

## Step 1: Read-Only Diagnostic Checks
1. Pull recent 153/129 events and note frequency and disk number (`Read-Only`):
```powershell
Get-WinEvent -FilterHashtable @{LogName='System'; Id=153,129; StartTime=(Get-Date).AddDays(-2)} | Select-Object TimeCreated, Id, ProviderName, Message | Format-List
```
2. Map the disk number in the event to a volume (`Read-Only`):
```powershell
Get-Disk | Select-Object Number, FriendlyName, SerialNumber, BusType, OperationalStatus, Size
```
3. Check MPIO path state (`Read-Only`):
```powershell
mpclaim.exe -s -d
Get-MSDSMGlobalDefaultLoadBalancePolicy
```
4. For iSCSI, check sessions and the storage NIC link state/errors (`Read-Only`):
```powershell
Get-IscsiSession | Select-Object TargetNodeAddress, IsConnected, NumberOfConnections
Get-NetAdapter | Select-Object Name, Status, LinkSpeed, MediaConnectionState
Get-NetAdapterStatistics | Select-Object Name, ReceivedDiscardedPackets, ReceivedPacketErrors, OutboundPacketErrors
```
5. Check physical disk health and reliability counters (`Read-Only`):
```powershell
Get-PhysicalDisk | Select-Object FriendlyName, MediaType, HealthStatus, OperationalStatus
Get-PhysicalDisk | Get-StorageReliabilityCounter | Select-Object DeviceId, ReadErrorsTotal, WriteErrorsTotal, ReadLatencyMax, WriteLatencyMax
```
6. Sample disk latency (`Read-Only`; sustained values above 0.025 s = 25 ms indicate a problem):
```powershell
Get-Counter '\LogicalDisk(*)\Avg. Disk sec/Read','\LogicalDisk(*)\Avg. Disk sec/Write','\LogicalDisk(*)\Current Disk Queue Length' -SampleInterval 2 -MaxSamples 10
```

## Step 2: Remediation Steps
1. Do not reboot or reset paths as a first response — this rarely fixes the cause and can turn a degraded path into an outage.
2. If a storage NIC shows link down/flapping, engage the network team to check the switch port before re-enabling (`Modifies State` — `Restart-NetAdapter` drops all I/O on that path; only do so if MPIO shows healthy alternate paths).
3. Confirm HBA/NIC firmware, driver and DSM versions match the storage vendor's support matrix; schedule updates via change control (`Modifies State`).

## Escalation
Engage the Storage/SAN team (and virtualisation team for VMs) with: event timestamps, disk serial/LUN, MPIO path output and latency samples. Ask them to correlate with array/switch logs for the same time window.
""",
    },
    {
        "title": "win-mem-check / High Memory Utilisation Triage SOP",
        "category": "Performance",
        "os_scope": "Windows Server 2016/2019/2022",
        "content_markdown": r"""## Symptoms
The `win-mem-check` monitor (or SCOM "Available Megabytes of Memory is too low") alerts. Users may report slowness, or the System log shows `Event ID 2004` (Resource Exhaustion Detector: low virtual memory).

## Step 1: Read-Only Diagnostic Checks
1. Compare physical memory available vs. commit charge (`Read-Only`):
```powershell
Get-Counter '\Memory\Available MBytes','\Memory\% Committed Bytes In Use','\Memory\Committed Bytes','\Memory\Commit Limit','\Memory\Pages/sec' -SampleInterval 2 -MaxSamples 5
```
Low *Available MBytes* with commit well below the limit usually means a cache is using RAM by design. Commit approaching the limit is the more serious condition (allocations will fail).
2. Top processes by private bytes (committed memory they own) (`Read-Only`):
```powershell
Get-Process | Sort-Object PrivateMemorySize64 -Descending | Select-Object -First 10 Name, Id, @{n='PrivateMB';e={[math]::Round($_.PrivateMemorySize64/1MB)}}, @{n='WorkingSetMB';e={[math]::Round($_.WorkingSet64/1MB)}}, Handles, StartTime
```
3. Check for steady growth (leak pattern) by sampling the suspect process over time (`Read-Only`):
```powershell
Get-Counter '\Process(<ProcessName>)\Private Bytes','\Process(<ProcessName>)\Handle Count' -SampleInterval 60 -MaxSamples 15
```
4. If `sqlservr.exe` is the top consumer, check the configured cap (`Read-Only`):
```powershell
Invoke-Sqlcmd -ServerInstance <Instance> -Query "SELECT name, value, value_in_use FROM sys.configurations WHERE name = 'max server memory (MB)';"
```
Equivalent: `EXEC sp_configure 'max server memory (MB)';` (requires *show advanced options* already enabled — do not change it to read the value).

## Step 2: Interpret the Result
- **Leak:** private bytes/handles climb steadily without levelling off, often since the last service restart. Capture evidence before acting.
- **Capped cache (e.g. SQL Server):** SQL holds memory up to `max server memory` and plateaus — this is expected. If the cap is unset (`2147483647`) or leaves less than ~4 GB / 10% for the OS, raise it with the DBA.
- **Misconfigured threshold:** a monitor alerting on % used for a dedicated SQL/Exchange host is noise; request a threshold override based on *Available MBytes* or commit instead.

## Step 3: Remediation Steps
1. Capture a memory dump of a leaking process for the vendor/owner before restarting (`Read-Only` to the service, writes a large file — ensure disk space):
```powershell
procdump.exe -ma <PID> D:\Dumps\
```
2. Restart the leaking service **only with application owner approval** (`Modifies State` — service outage for its duration; rollback: start the service again):
```powershell
Restart-Service -Name <ServiceName>
```
3. Changes to SQL `max server memory` are made by the DBA via change control (`Modifies State` — takes effect immediately, can flush buffer pool).

## Escalation
If commit charge is above 90% of the commit limit and rising, escalate immediately to the application owner — the server is at risk of allocation failures. Attach the counter samples and top-process output.
""",
    },
    {
        "title": "SCOM Health Service Heartbeat Failure SOP",
        "category": "Monitoring",
        "os_scope": "Windows Server 2016/2019/2022 (SCOM 2019/2022 agent)",
        "content_markdown": r"""## Symptoms
SCOM raises "Health Service Heartbeat Failure" and often "Failed to Connect to Computer" for the agent. The computer shows as grey (not monitored) in the Operations console.

## Step 1: Read-Only Diagnostic Checks (Decision Tree)
1. **Is the server reachable at all?** (`Read-Only`)
```powershell
Test-Connection -ComputerName <Server> -Count 4
Test-NetConnection -ComputerName <Server> -Port 3389
```
If there is no response and "Failed to Connect to Computer" is also raised, treat it as a server outage: follow the *Server Unreachable / Failed to Connect SOP* and check the out-of-band console (iLO/iDRAC/vCenter).
2. **Is the Health Service running, or crashing?** (`Read-Only`)
```powershell
Get-Service -ComputerName <Server> -Name HealthService | Select-Object Name, Status, StartType
Get-WinEvent -ComputerName <Server> -FilterHashtable @{LogName='System'; ProviderName='Service Control Manager'; Id=7031,7034} -MaxEvents 10 | Where-Object Message -match 'Health Service|Microsoft Monitoring Agent'
```
3. **Can the agent reach its management server on TCP 5723?** Run on the agent (`Read-Only`):
```powershell
Test-NetConnection -ComputerName <ManagementServer> -Port 5723
Get-WinEvent -LogName 'Operations Manager' -MaxEvents 30 | Where-Object Id -in 20070,21001,21006,20057 | Select-Object TimeCreated, Id, Message
```
`21006` = cannot connect to the management server; `20070` = not authorised (agent not approved or removed); `20057`/`21001` = certificate/no failover available.
4. **Is there free disk space for the Health Service State folder?** (`Read-Only`)
```powershell
Get-Volume -DriveLetter C | Select-Object DriveLetter, SizeRemaining
Get-ChildItem 'C:\Program Files\Microsoft Monitoring Agent\Agent\Health Service State' -Recurse -File | Measure-Object Length -Sum
```

## Step 2: Remediation Steps
1. If the service is stopped, start it (`Modifies State` — resumes monitoring, low risk):
```powershell
Start-Service -Name HealthService
```
2. If TCP 5723 is blocked, engage the network/firewall team with source, destination and port; do not change host firewall rules without a change.
3. If disk is full, free space first (see *Low Logical Disk Free Space SOP*), then restart the service.
4. If the service runs but heartbeats still fail, or the state store is corrupt (events 1100x/ESE errors), flush the Health Service cache (`Modifies State` — queued, unsent data is discarded and the agent re-downloads its management packs; expect 5-15 minutes of re-initialisation):
```powershell
Stop-Service -Name HealthService
Rename-Item 'C:\Program Files\Microsoft Monitoring Agent\Agent\Health Service State' 'Health Service State.old'
Start-Service -Name HealthService
```
Delete `Health Service State.old` once the agent shows healthy.

## Escalation
If heartbeats do not resume within 15 minutes after the above, or event `20070` is logged, engage the SCOM team to check agent approval, management server health and the agent's primary/failover assignment.
""",
    },
    {
        "title": "SCOM Agent High CPU (MonitoringHost.exe) SOP",
        "category": "Monitoring",
        "os_scope": "Windows Server 2016/2019/2022 (SCOM 2019/2022 agent)",
        "content_markdown": r"""## Symptoms
`MonitoringHost.exe` (or child `cscript.exe`/`powershell.exe` processes it spawns) consumes sustained high CPU on a monitored server. Application owners may report that "the monitoring agent is slowing the server".

## Step 1: Read-Only Diagnostic Checks
1. Identify the MonitoringHost instances and their CPU usage (`Read-Only`):
```powershell
Get-Process MonitoringHost, HealthService -ErrorAction SilentlyContinue | Sort-Object CPU -Descending | Select-Object Name, Id, CPU, @{n='PrivateMB';e={[math]::Round($_.PrivateMemorySize64/1MB)}}, StartTime
```
2. Find script workflows spawned by the agent — the command line reveals the script and management pack (`Read-Only`):
```powershell
$mh = (Get-Process MonitoringHost).Id
Get-CimInstance Win32_Process | Where-Object { $_.ParentProcessId -in $mh } | Select-Object ProcessId, Name, CommandLine
```
3. Review the Operations Manager event log for failing/time-out workflows (`Read-Only`):
```powershell
Get-WinEvent -FilterHashtable @{LogName='Operations Manager'; Id=21402,21405,4502; StartTime=(Get-Date).AddHours(-24)} | Group-Object Id | Select-Object Name, Count
Get-WinEvent -FilterHashtable @{LogName='Operations Manager'; Id=21402,21405,4502} -MaxEvents 10 | Format-List TimeCreated, Id, Message
```
`21402` = script wrote to stderr / was forced to terminate after timeout; `21405` = script returned no valid output; `4502` = a module/workflow threw an exception. The message names the workflow and management pack.
4. Check for recently imported or updated management packs (`Read-Only`, run on a management server):
```powershell
Import-Module OperationsManager
Get-SCOMManagementPack | Sort-Object LastModified -Descending | Select-Object -First 10 DisplayName, Version, LastModified
```

## Step 2: Remediation Steps
1. Correlate the CPU onset time with the MP import time and the workflows named in events 21402/21405/4502.
2. Request the SCOM team create an override (in a dedicated override MP, never the Default MP) to increase the interval or disable the offending rule/monitor for this server or group (`Modifies State` — reduces monitoring coverage for that workflow; rollback by deleting the override).
3. Do not kill `MonitoringHost.exe` or `HealthService` repeatedly — the workflows will restart and monitoring is lost while the agent re-initialises. A single restart of `HealthService` is acceptable as a temporary relief with the SCOM team's agreement (`Modifies State` — brief monitoring gap).
```powershell
Restart-Service -Name HealthService
```

## Escalation
Engage the SCOM team with the workflow names, event counts, child-process command lines and MP versions. If a vendor MP is at fault, they should check for an updated MP version or raise a vendor case.
""",
    },
    {
        "title": "Server Unreachable / Failed to Connect SOP",
        "category": "Services",
        "os_scope": "Windows Server 2016/2019/2022",
        "content_markdown": r"""## Symptoms
Monitoring raises "Failed to Connect to Computer" or a ping-down alert; RDP and file shares to the server time out. This frequently follows a patching window reboot.

## Step 1: Read-Only Diagnostic Checks
1. Test basic reachability and DNS resolution from a jump host (`Read-Only`):
```powershell
Resolve-DnsName <Server>
Test-Connection -ComputerName <Server> -Count 4
```
2. Test the key management ports — RDP, SMB and WinRM (`Read-Only`):
```powershell
3389, 445, 5985 | ForEach-Object { Test-NetConnection -ComputerName <Server> -Port $_ | Select-Object ComputerName, RemotePort, TcpTestSucceeded }
```
Ping failing but ports open usually means ICMP is blocked (not an outage). All failing points to the server being down, hung or isolated.
3. Open the out-of-band console (`Read-Only` — view only): iLO/iDRAC for physical hosts, vCenter/Hyper-V Manager console for VMs. Note the screen state:
   - Login screen/desktop: OS is up — suspect network/NIC/firewall.
   - "Working on updates" / "Getting Windows ready" with a percentage: update installation in progress.
   - Blue screen, black screen or hung boot: capture a screenshot for the incident.
4. Check VM/host resource state in the hypervisor (CPU 100%, datastore full, VM paused) (`Read-Only`).
5. Once reachable, review the last shutdown/restart events (`Read-Only`):
```powershell
Get-WinEvent -ComputerName <Server> -FilterHashtable @{LogName='System'; Id=1074,6005,6006,6008} -MaxEvents 15 | Select-Object TimeCreated, Id, Message
```
`1074` = planned restart (who/which process and reason); `6006` = clean shutdown; `6005` = Event Log started (boot); `6008` = previous shutdown was unexpected (crash or power loss).

## Step 2: Remediation Steps — Wait vs Power-Cycle
1. **Updates are installing:** wait. Allow at least 60 minutes (longer for cumulative updates on 2016) while the console shows progress or the hypervisor shows disk activity. Power-cycling during update installation can corrupt the component store and leave the OS unbootable.
2. **Genuinely hung** (no console response, no disk/CPU activity for 30+ minutes, or a BSOD that does not auto-restart): power-cycle via the out-of-band console with incident approval (`Modifies State` — unsaved data lost; risk of file system/update corruption — record the screen first).
```powershell
Restart-VM -Name <VMName> -Force   # Hyper-V host, only if approved
```
3. **OS up but network unreachable:** check the NIC from the console (`Get-NetAdapter`, `Get-NetIPConfiguration`) and engage the network team before re-enabling adapters (`Modifies State`).
4. After recovery, confirm services and that the patch level is as expected (`Read-Only`):
```powershell
Get-HotFix | Sort-Object InstalledOn -Descending | Select-Object -First 5
Get-Service | Where-Object { $_.StartType -eq 'Automatic' -and $_.Status -ne 'Running' }
```

## Escalation
If the server fails to boot after a power-cycle, shows repeated `6008` events or a BSOD, escalate to the Wintel L3 / hardware vendor with console screenshots and the timeline.
""",
    },
    {
        "title": "Failover Cluster Witness Unavailable SOP",
        "category": "Clustering",
        "os_scope": "Windows Server 2016/2019/2022 (Failover Clustering)",
        "content_markdown": r"""## Symptoms
Failover Cluster Manager shows the *File Share Witness* or *Cloud Witness* resource as Failed. The System log on cluster nodes shows `Event ID 1564` (file share witness failed to arbitrate for the share) and `Event ID 1069` (cluster resource failed).

## Step 1: Read-Only Diagnostic Checks
1. Confirm quorum configuration and witness resource state (`Read-Only`):
```powershell
Get-ClusterQuorum | Format-List Cluster, QuorumResource, QuorumType
Get-ClusterResource | Where-Object ResourceType -like '*Witness*' | Format-List Name, State, OwnerNode, ResourceType
Get-ClusterResource -Name 'File Share Witness' | Get-ClusterParameter
```
2. Review recent witness/resource events (`Read-Only`):
```powershell
Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Microsoft-Windows-FailoverClustering'; Id=1564,1069,1177} -MaxEvents 20 | Select-Object TimeCreated, Id, Message
```
3. From each node, test SMB access to the witness share path shown in the parameters (`Read-Only`):
```powershell
Test-NetConnection -ComputerName <WitnessServer> -Port 445
Test-Path '\\<WitnessServer>\<WitnessShare>'
```
The cluster computer object (CNO) needs Full Control on both the share and NTFS permissions.
4. Assess the current risk — node votes and dynamic quorum (`Read-Only`):
```powershell
Get-ClusterNode | Select-Object Name, State, NodeWeight, DynamicWeight
(Get-Cluster).DynamicQuorum
(Get-Cluster).WitnessDynamicWeight
```

## Step 2: Risk Assessment
- With all nodes up and dynamic quorum enabled, the cluster stays online; the witness loss reduces tolerance for further failures.
- In a 2-node cluster, losing the witness means one more node failure (or a network partition) can take the whole cluster offline. Treat as **P2** and avoid any node maintenance until resolved.

## Step 3: Remediation Steps
1. Restore the witness share: work with the file server owner to fix server availability, share and CNO permissions. Then bring the resource online (`Modifies State` — low risk, restores the witness vote):
```powershell
Start-ClusterResource -Name 'File Share Witness'
```
2. If the share cannot be restored quickly, temporarily switch witness type **under an emergency change** (`Modifies State` — changes quorum configuration; rollback by re-running `Set-ClusterQuorum -FileShareWitness` with the original path):
```powershell
Set-ClusterQuorum -CloudWitness -AccountName <StorageAccount> -AccessKey <Key>
# or, if a small shared disk is available to all nodes:
Set-ClusterQuorum -DiskWitness '<Cluster Disk Name>'
```
3. Record the original quorum settings (Step 1 output) in the change before modifying anything.

## Escalation
Engage the Clustering/Wintel L3 team if the witness cannot be restored, nodes show `DynamicWeight` 0 unexpectedly, or event 1177 (cluster lost quorum) appears.
""",
    },
    {
        "title": "DHCP Scope Utilisation High SOP",
        "category": "Networking",
        "os_scope": "Windows Server 2016/2019/2022 (DHCP Server role)",
        "content_markdown": r"""## Symptoms
Monitoring alerts on DHCP scope utilisation above threshold (e.g. 85%). The System log on the DHCP server shows `Event ID 1020` (scope is X percent full) or `Event ID 1063` (no addresses available to lease in the scope). New clients receive APIPA (`169.254.x.x`) addresses.

## Step 1: Read-Only Diagnostic Checks
1. Show utilisation for all scopes (`Read-Only`):
```powershell
Get-DhcpServerv4ScopeStatistics | Sort-Object PercentageInUse -Descending | Select-Object ScopeId, Free, InUse, Reserved, PercentageInUse
```
2. Show scope ranges, exclusions and lease duration (`Read-Only`):
```powershell
Get-DhcpServerv4Scope | Select-Object ScopeId, Name, StartRange, EndRange, LeaseDuration, State
Get-DhcpServerv4ExclusionRange -ScopeId <ScopeId>
```
3. Review the DHCP events (`Read-Only`):
```powershell
Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Microsoft-Windows-DHCP-Server'; Id=1020,1063} -MaxEvents 20 | Select-Object TimeCreated, Id, Message
```
4. Inspect the leases — look for many short-lived, guest or unknown devices (`Read-Only`):
```powershell
Get-DhcpServerv4Lease -ScopeId <ScopeId> -AllLeases | Group-Object AddressState | Select-Object Name, Count
Get-DhcpServerv4Lease -ScopeId <ScopeId> | Sort-Object LeaseExpiryTime | Select-Object IPAddress, ClientId, HostName, LeaseExpiryTime -First 30
```
5. Review the DHCP audit logs for lease churn or a rogue/looping client (`Read-Only`):
```powershell
Get-Content C:\Windows\System32\dhcp\DhcpSrvLog-$((Get-Date).DayOfWeek.ToString().Substring(0,3)).log -Tail 100
```

## Step 2: Remediation Steps
1. For guest/wireless/transient scopes, reduce lease duration, e.g. from 8 days to 8 hours (`Modifies State` — clients renew more frequently and DHCP load increases slightly; rollback by restoring the previous `LeaseDuration`). On failover-paired servers, apply via the failover relationship/replicate the scope:
```powershell
Set-DhcpServerv4Scope -ScopeId <ScopeId> -LeaseDuration (New-TimeSpan -Hours 8)
```
2. Remove confirmed stale or BAD_ADDRESS leases (`Modifies State` — addresses return to the pool; only remove leases you have verified are not in use):
```powershell
Remove-DhcpServerv4Lease -ScopeId <ScopeId> -BadLeases
Remove-DhcpServerv4Lease -IPAddress <StaleIP>
```
3. Scope extension or exclusion changes require the network team — the subnet mask, router/VLAN and firewall rules must support the new range. Raise a change; do not extend a scope beyond its subnet.

## Escalation
If utilisation reaches 100% (`Event ID 1063`) and users are impacted, escalate to the network team immediately as a P2 with the scope statistics and lease output.
""",
    },
    {
        "title": "WMI / SNMP Monitoring Polling Failure SOP",
        "category": "Monitoring",
        "os_scope": "Windows Server 2016/2019/2022",
        "content_markdown": r"""## Symptoms
Agentless monitoring (WMI- or SNMP-based) reports "WMI query failed", "RPC server unavailable", "Access denied" or "SNMP timeout" for a server, while the server itself is up and reachable over RDP.

## Step 1: Read-Only Diagnostic Checks
1. Verify the WMI and SNMP services (`Read-Only`):
```powershell
Get-Service -ComputerName <Server> -Name Winmgmt, SNMP -ErrorAction SilentlyContinue | Select-Object Name, Status, StartType
```
2. Test WMI remotely from the monitoring/poller server (`Read-Only`):
```powershell
Get-CimInstance -ClassName Win32_OperatingSystem -ComputerName <Server> | Select-Object CSName, Caption, LastBootUpTime
Get-WmiObject -Class Win32_OperatingSystem -ComputerName <Server>   # DCOM path, as used by most pollers
```
3. Test network reachability — WMI uses RPC on TCP 135 plus dynamic ports (49152-65535); SNMP uses UDP 161 (`Read-Only`):
```powershell
Test-NetConnection -ComputerName <Server> -Port 135
Get-NetUDPEndpoint -LocalPort 161   # run on the target to confirm SNMP is listening
```
`Test-NetConnection` cannot test UDP; use the monitoring tool's SNMP test or `snmpwalk` from the poller.
4. Check Windows Firewall rules on the target (`Read-Only`):
```powershell
Get-NetFirewallRule -DisplayGroup 'Windows Management Instrumentation (WMI)' | Select-Object DisplayName, Enabled, Profile
Get-NetFirewallRule -DisplayName 'SNMP*' | Select-Object DisplayName, Enabled, Profile
Get-NetConnectionProfile | Select-Object InterfaceAlias, NetworkCategory
```
5. Look for a recent Group Policy change (firewall, DCOM or SNMP community/permitted managers) (`Read-Only`):
```powershell
gpresult /h C:\Temp\gpresult.html
Get-WinEvent -LogName 'Microsoft-Windows-GroupPolicy/Operational' -MaxEvents 30 | Where-Object Id -in 4004,5312,7016,8004 | Select-Object TimeCreated, Id, Message
```
6. Check WMI repository consistency **before** any repair (`Read-Only`):
```powershell
winmgmt /verifyrepository
```

## Step 2: Remediation Steps
1. Start a stopped service (`Modifies State` — low risk):
```powershell
Start-Service -Name Winmgmt   # or SNMP
```
2. If GPO changed firewall/SNMP settings, engage the GPO owner to correct the policy rather than overriding locally (local changes are reverted at the next refresh).
3. For "Access denied", confirm the monitoring account is in the expected local group (e.g. *Performance Monitor Users*, *Distributed COM Users*) and has WMI namespace permissions (`Modifies State` if changed — via change control).
4. Only if `/verifyrepository` reports the repository is **inconsistent**, salvage it (`Modifies State` — rebuilds the repository; restarting Winmgmt restarts dependent services such as IP Helper/SMS agents). Never use `/resetrepository` without L3 approval — it discards third-party WMI classes:
```powershell
winmgmt /salvagerepository
```

## Escalation
Engage the monitoring team with the CIM test output and firewall/GPO findings, and the network team if TCP 135 or UDP 161 is blocked between the poller and the server.
""",
    },
    {
        "title": "RDS Temporary Profile (User Profile Service 1511/1515) SOP",
        "category": "RDP",
        "os_scope": "Windows Server 2016/2019/2022 (Remote Desktop Session Host)",
        "content_markdown": r"""## Symptoms
A user logs on to an RDS session host and receives "You've been signed in with a temporary profile". Desktop, files and settings appear missing. The Application log shows `Event ID 1511` (Windows cannot find the local profile and is logging you on with a temporary profile) and/or `Event ID 1515` (Windows has backed up this user's profile).

## Step 1: Read-Only Diagnostic Checks
1. Confirm the events and the affected user (`Read-Only`):
```powershell
Get-WinEvent -FilterHashtable @{LogName='Application'; ProviderName='Microsoft-Windows-User Profiles Service'; Id=1511,1515} -MaxEvents 10 | Select-Object TimeCreated, Id, UserId, Message
```
2. Resolve the user's SID (`Read-Only`):
```powershell
(New-Object System.Security.Principal.NTAccount('<DOMAIN>\<user>')).Translate([System.Security.Principal.SecurityIdentifier]).Value
```
3. Inspect the ProfileList for a duplicate `<SID>` and `<SID>.bak` key (`Read-Only`):
```powershell
Get-ChildItem 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList' | Where-Object PSChildName -like '<SID>*' | ForEach-Object { Get-ItemProperty $_.PSPath | Select-Object PSChildName, ProfileImagePath, State, RefCount }
```
Typical fault: `<SID>.bak` points to the real `C:\Users\<user>` folder, while `<SID>` points to `C:\Users\TEMP` or has a non-zero `State`.
4. Confirm the user is logged off from **all** session hosts in the collection (`Read-Only`):
```powershell
quser /server:<SessionHost>
Get-RDUserSession -ConnectionBroker <Broker> | Where-Object UserName -eq '<user>'
```

## Step 2: Remediation Steps
1. Ensure the user is fully logged off everywhere (log off any disconnected session with their agreement) (`Modifies State` — unsaved work in that session is lost):
```powershell
logoff <SessionId> /server:<SessionHost>
```
2. Back up the ProfileList key before any change (`Read-Only` to the system, writes a file):
```powershell
reg export "HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList" C:\Temp\ProfileList_<SID>_backup.reg /y
```
3. Fix the duplicate key (`Modifies State` — rollback by importing the backup `.reg` file):
   - If `<SID>.bak` points to the correct profile folder: rename `<SID>` (the temporary one) to `<SID>.old`, rename `<SID>.bak` to `<SID>`, then set `State` = 0 and `RefCount` = 0 on it.
   - If only `<SID>.bak` exists: rename it to `<SID>` and reset `State`/`RefCount` to 0.
```powershell
$pl = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList'
Rename-Item "$pl\<SID>" '<SID>.old'
Rename-Item "$pl\<SID>.bak" '<SID>'
Set-ItemProperty "$pl\<SID>" -Name State -Value 0
Set-ItemProperty "$pl\<SID>" -Name RefCount -Value 0 -ErrorAction SilentlyContinue
```
4. Ask the user to log on again and verify (`Read-Only`): desktop/files present, `$env:USERPROFILE` is `C:\Users\<user>` (not `TEMP`), and no new 1511 event. Then remove the `<SID>.old` key.
5. If User Profile Disks/FSLogix are in use, check the profile container (VHDX) is not locked by another host before editing the registry.

## Escalation
If the profile folder is missing or corrupt (NTUSER.DAT unreadable), escalate to the RDS/EUC team for a profile restore from backup.
""",
    },
    {
        "title": "New Server DNS & Active Directory Integration Checklist SOP",
        "category": "Active Directory",
        "os_scope": "Windows Server 2016/2019/2022",
        "content_markdown": r"""## Symptoms
Use this checklist when commissioning a new Windows Server so that it is correctly joined to the domain, resolvable in DNS, receives the right Group Policy and is ready for monitoring. Also use it to diagnose a new build that fails authentication, GPO or monitoring checks.

## Step 1: Read-Only Diagnostic Checks (Pre-Join)
1. Confirm the server uses the domain DNS servers and can locate a DC (`Read-Only`):
```powershell
Get-DnsClientServerAddress -AddressFamily IPv4 | Where-Object ServerAddresses
nltest /dsgetdc:<domain.fqdn>
Resolve-DnsName _ldap._tcp.dc._msdcs.<domain.fqdn> -Type SRV
```
2. Confirm the computer name is unique and the target OU exists (`Read-Only`):
```powershell
Get-ADComputer -Filter "Name -eq '<NewServer>'"
Get-ADOrganizationalUnit -Identity 'OU=<Servers>,DC=<domain>,DC=<tld>'
```

## Step 2: Remediation Steps (Build)
1. Join the domain directly into the correct OU (`Modifies State` — creates the computer account and reboots; rollback: `Remove-Computer` and delete the AD object):
```powershell
Add-Computer -DomainName <domain.fqdn> -OUPath 'OU=<Servers>,DC=<domain>,DC=<tld>' -Credential (Get-Credential) -Restart
```
2. Register DNS and verify the A record (`Modifies State` for the registration, low risk):
```powershell
ipconfig /registerdns
Resolve-DnsName <NewServer>.<domain.fqdn> -Type A
```
3. Verify the PTR record; create it if reverse registration is not automatic (`Modifies State` — adds a reverse lookup record; rollback with `Remove-DnsServerResourceRecord`):
```powershell
Resolve-DnsName <IPAddress> -Type PTR
Add-DnsServerResourceRecordPtr -ComputerName <DNSServer> -ZoneName '<x.y.z>.in-addr.arpa' -Name '<lastOctet>' -PtrDomainName '<NewServer>.<domain.fqdn>'
```

## Step 3: Post-Join Validation (`Read-Only`)
1. Confirm OU placement and the secure channel:
```powershell
Get-ADComputer <NewServer> -Properties CanonicalName, OperatingSystem | Select-Object Name, CanonicalName, OperatingSystem
Test-ComputerSecureChannel -Verbose
```
2. Apply and validate Group Policy (`gpupdate` re-applies policy — `Modifies State`, low risk):
```powershell
gpupdate /force
gpresult /r /scope computer
```
Check the expected baseline, firewall and monitoring GPOs are listed under *Applied Group Policy Objects* and none are *Filtered Out* unexpectedly.
3. Confirm AD replication is healthy so the new object is visible on all DCs:
```powershell
repadmin /replsummary
repadmin /showobjmeta <DC> "CN=<NewServer>,OU=<Servers>,DC=<domain>,DC=<tld>"
```
4. Monitoring hints: confirm the server is in the correct monitoring group/OU-based discovery, the SCOM agent (if used) can reach TCP 5723, WinRM is listening (`Test-WSMan <NewServer>`), and the server appears healthy in the console before handover.

## Escalation
Engage the AD/DNS team if `repadmin /replsummary` shows failures, the PTR zone does not exist, or the secure channel test fails after the join.
""",
    },
]
