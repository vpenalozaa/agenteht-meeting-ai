<#
.SYNOPSIS
    Registra (ou remove) no Agendador de Tarefas do Windows o follow-up diário
    das tarefas vencidas do AgenteHT.

.DESCRIPTION
    Cria a tarefa "AgenteHT - Follow-up de tarefas vencidas", que roda de
    segunda a sexta às 9h:

        <projeto>\venv\Scripts\python.exe src\main.py followup [--producao]

    com a pasta do projeto como diretório de trabalho (o .env e o banco são
    lidos de lá). Sem -Producao, o comando roda em modo teste: tudo vai para
    FOLLOWUP_EMAIL_TESTE do .env.

    Limitação: o Agendador só roda com o PC ligado. Se o PC estiver desligado
    ou suspenso às 9h, a execução é feita assim que ele voltar (opção
    StartWhenAvailable); se ficar desligado o dia todo, aquele dia é pulado.

    Este script não é executado automaticamente pelo AgenteHT: rode-o você
    mesmo, uma vez, no PowerShell.

.PARAMETER Producao
    Agenda com --producao (cobra os responsáveis de verdade).

.PARAMETER Horario
    Horário diário, no formato HH:mm. Padrão: 09:00.

.PARAMETER Remover
    Remove a tarefa agendada em vez de criá-la.

.EXAMPLE
    .\scripts\agendar_followup.ps1                  # modo teste, 9h
    .\scripts\agendar_followup.ps1 -Producao        # cobrança real
    .\scripts\agendar_followup.ps1 -Horario 08:30
    .\scripts\agendar_followup.ps1 -Remover
#>
[CmdletBinding()]
param(
    [switch]$Producao,
    [string]$Horario = "09:00",
    [switch]$Remover
)

$ErrorActionPreference = "Stop"
$NomeTarefa = "AgenteHT - Follow-up de tarefas vencidas"

if ($Remover) {
    if (Get-ScheduledTask -TaskName $NomeTarefa -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $NomeTarefa -Confirm:$false
        Write-Host "Tarefa agendada removida: $NomeTarefa"
    } else {
        Write-Host "Nenhuma tarefa agendada com o nome: $NomeTarefa"
    }
    return
}

# A raiz do projeto é a pasta acima de scripts\.
$Projeto = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Projeto "venv\Scripts\python.exe"
$Main = Join-Path $Projeto "src\main.py"

if (-not (Test-Path $Python)) {
    throw "Python do venv não encontrado em $Python. Crie o ambiente virtual antes (veja o README)."
}
if (-not (Test-Path $Main)) {
    throw "src\main.py não encontrado em $Projeto."
}

try {
    $Hora = [datetime]::ParseExact($Horario, "HH:mm", $null)
} catch {
    throw "Horário inválido: '$Horario'. Use HH:mm, por exemplo 09:00."
}

$Argumentos = "`"$Main`" followup"
if ($Producao) {
    $Argumentos += " --producao"
}

$Acao = New-ScheduledTaskAction -Execute $Python -Argument $Argumentos -WorkingDirectory $Projeto
$Gatilho = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $Hora
$Opcoes = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew

$Modo = if ($Producao) { "PRODUÇÃO (cobra os responsáveis)" } else { "teste (tudo vai para FOLLOWUP_EMAIL_TESTE)" }

Register-ScheduledTask `
    -TaskName $NomeTarefa `
    -Description "AgenteHT: cobra por e-mail (via n8n) os responsáveis por tarefas vencidas. Modo: $Modo." `
    -Action $Acao `
    -Trigger $Gatilho `
    -Settings $Opcoes `
    -Force | Out-Null

Write-Host "Tarefa agendada: $NomeTarefa"
Write-Host "  Quando:  segunda a sexta, às $($Hora.ToString('HH:mm'))"
Write-Host "  Modo:    $Modo"
Write-Host "  Comando: $Python $Argumentos"
Write-Host ""
Write-Host "Para rodar agora:  Start-ScheduledTask -TaskName '$NomeTarefa'"
Write-Host "Para remover:      .\scripts\agendar_followup.ps1 -Remover"
