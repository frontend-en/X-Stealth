# Start Codex with the official read-only X MCP for this workspace.
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$projectPython = Join-Path $projectRoot 'backend/.venv/Scripts/python.exe'
$tokenName = 'X_BEARER_TOKEN'
$previousToken = [Environment]::GetEnvironmentVariable($tokenName, 'Process')
$codex = Get-Command codex.cmd -CommandType Application

try {
    if ([string]::IsNullOrWhiteSpace($previousToken)) {
        if (-not (Test-Path -LiteralPath $projectPython -PathType Leaf)) {
            throw 'Set X_BEARER_TOKEN for this process or initialize the backend virtual environment.'
        }

        $readToken = @'
import sys
from pathlib import Path
from dotenv import dotenv_values

root = Path(sys.argv[1])
for env_file in (root / ".env", root / "backend" / ".env"):
    if env_file.is_file():
        value = dotenv_values(env_file, encoding="utf-8-sig", interpolate=False).get("X_BEARER_TOKEN")
        if value and value.strip():
            if "\r" in value or "\n" in value:
                sys.exit(1)
            sys.stdout.write(value.strip())
            break
else:
    sys.exit(1)
'@
        $token = & $projectPython -c $readToken $projectRoot
        if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($token)) {
            throw 'X_BEARER_TOKEN is missing or invalid in the project environment.'
        }
        [Environment]::SetEnvironmentVariable($tokenName, $token, 'Process')
    }

    Push-Location -LiteralPath $projectRoot
    try {
        & $codex.Source `
            -c 'mcp_servers.x_readonly.url="https://api.x.com/mcp?read_only=true"' `
            -c 'mcp_servers.x_readonly.bearer_token_env_var="X_BEARER_TOKEN"' `
            @args
        $status = $LASTEXITCODE
    }
    finally {
        Pop-Location
    }
}
finally {
    [Environment]::SetEnvironmentVariable($tokenName, $previousToken, 'Process')
}

exit $status
