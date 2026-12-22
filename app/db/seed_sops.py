from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.demo_sops import DEMO_SOPS
from app.db.models import KnowledgeDocument, User

SAMPLE_SOPS = [
    {
        "title": "RDP Connectivity Failure (Error 0x204) SOP",
        "category": "RDP",
        "os_scope": "Windows Server 2019/2022",
        "content_markdown": """## Symptoms
Administrators receive Remote Desktop Error `0x204` or connection timeouts when connecting to a Windows Server host over TCP 3389.

## Step 1: Read-Only Diagnostic Checks
1. Verify TCP 3389 reachability from the jump host (`Read-Only`):
```powershell
Test-NetConnection -ComputerName <TargetServer> -Port 3389
```
2. Check Remote Desktop Services (`TermService`) status (`Read-Only`):
```powershell
Get-Service -Name TermService, UmRdpService | Select-Object Name, Status, StartType
```
3. Inspect TerminalServices-LocalSessionManager Event Logs (`Read-Only`):
```powershell
Get-WinEvent -LogName "Microsoft-Windows-TerminalServices-LocalSessionManager/Operational" -MaxEvents 15
```

## Step 2: Remediation Steps
1. If `TermService` is stopped, restart it (`Modifies State` — active RDP sessions may briefly reset):
```powershell
Restart-Service -Name TermService -Force
```
2. Confirm Windows Firewall allows Remote Desktop on the Domain profile (`Read-Only` check first):
```powershell
Get-NetFirewallRule -DisplayGroup "Remote Desktop" | Select-Object DisplayName, Enabled, Profile
```
""",
    },
    {
        "title": "High CPU Utilisation & LSASS Investigation SOP",
        "category": "Performance",
        "os_scope": "Windows Server 2016/2019/2022",
        "content_markdown": """## Symptoms
Sustained CPU utilisation above 90%, slow RDP/interactive logins, or Domain Controller authentication delays caused by `lsass.exe` or `w3wp.exe`.

## Step 1: Read-Only Diagnostic Checks
1. Identify top CPU-consuming processes (`Read-Only`):
```powershell
Get-Process | Sort-Object CPU -Descending | Select-Object -First 10 Name, Id, CPU, WorkingSet64
```
2. Sample 5 seconds of processor time per process (`Read-Only`):
```powershell
Get-Counter "\\Process(*)\\% Processor Time" -SampleInterval 1 -MaxSamples 5
```
3. Check for LDAP/NTLM authentication storms in Security log (`Event ID 4625` / `4776`) (`Read-Only`):
```powershell
Get-WinEvent -FilterHashtable @{LogName='Security'; Id=4625} -MaxEvents 20
```

## Step 2: Escalation & Safe Mitigation
- Never kill `lsass.exe` (causes immediate BSOD/reboot).
- If a third-party monitoring/AV agent is spiking alongside `lsass.exe`, verify exclusions and escalate to Security/AD Operations with the captured process counter output.
""",
    },
    {
        "title": "IIS HTTP 503 Service Unavailable SOP",
        "category": "IIS",
        "os_scope": "Windows Server 2019/2022 (IIS 10)",
        "content_markdown": """## Symptoms
Users receive `HTTP Error 503. The service is unavailable.` when accessing an IIS-hosted web application.

## Step 1: Read-Only Diagnostic Checks
1. Check IIS Application Pool states (`Read-Only`):
```powershell
Import-Module WebAdministration
Get-ChildItem IIS:\\AppPools | Select-Object Name, State
```
2. Check WAS (Windows Process Activation Service) and W3SVC (`Read-Only`):
```powershell
Get-Service WAS, W3SVC | Select-Object Name, Status
```
3. Check System Event Log for WAS rapid-fail protection (`Event ID 5002`, `5009`) (`Read-Only`):
```powershell
Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Microsoft-Windows-WAS'} -MaxEvents 15
```

## Step 2: Remediation Steps
1. Verify service account password/permissions before starting the stopped App Pool (`Modifies State` — resumes traffic to the app pool):
```powershell
Start-WebAppPool -Name "<AppPoolName>"
```
""",
    },
]


# The first three samples shipped with the app. They are archived once the demo set below is seeded,
# because they do not match the demo tickets and only add irrelevant citations.
LEGACY_SOP_TITLES = {item["title"] for item in SAMPLE_SOPS}


async def seed_sample_sops(db: AsyncSession) -> int:
    """Make sure every demo SOP exists as an approved document, and archive the legacy samples.

    Idempotent: documents are matched by title, so reviewers' edits and anything else in the
    knowledge base are left alone. Returns how many documents were added or archived.
    Indexing is left to `refresh_indexes`, which runs on every startup.
    """
    admin_res = await db.execute(select(User).where(User.role == "admin").limit(1))
    admin = admin_res.scalar_one_or_none()
    if not admin:
        return 0

    existing_res = await db.execute(select(KnowledgeDocument))
    existing = existing_res.scalars().all()
    titles = {d.title for d in existing}
    changed = 0

    for item in DEMO_SOPS:
        if item["title"] in titles:
            continue
        db.add(
            KnowledgeDocument(
                title=item["title"],
                category=item["category"],
                os_scope=item["os_scope"],
                source_type="sop",
                content_markdown=item["content_markdown"],
                status="approved",
                version=1,
                submitted_by=admin.id,
                reviewed_by=admin.id,
                review_notes="Demo SOP seeded at startup",
            )
        )
        changed += 1

    for doc in existing:
        if doc.title in LEGACY_SOP_TITLES and doc.status == "approved":
            doc.status = "archived"
            doc.review_notes = "Replaced by the demo SOP set"
            changed += 1

    await db.commit()
    return changed
