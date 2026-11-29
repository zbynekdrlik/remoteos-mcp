# Slovnormal shop PC: performance settings + a clean taskbar. Reversible; deletes no files, removes no programs.
# Record the old values on the PC's ticket first. Check that OneDrive is not signed in before running it.
$ErrorActionPreference='Continue'
function SetV($p,$n,$v){ try { if(-not (Test-Path $p)){ New-Item $p -Force -ErrorAction Stop | Out-Null }; New-ItemProperty $p -Name $n -Value $v -PropertyType DWord -Force -ErrorAction Stop | Out-Null } catch { "FAILED $p $n : $_" } }
powercfg /setactive 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c
powercfg /change standby-timeout-ac 0; powercfg /change standby-timeout-dc 0; powercfg /hibernate off
foreach($s in 'WSearch','SysMain','DiagTrack'){ try { Set-Service $s -StartupType Disabled -ErrorAction Stop; Stop-Service $s -Force -ErrorAction Stop } catch { "FAILED $s : $_" } }
$run='HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
(Get-Item $run).Property | ? { $_ -eq 'OneDrive' -or $_ -like 'MicrosoftEdgeAutoLaunch*' } | % { "removed autostart $_ = " + (Get-ItemProperty $run).$_; Remove-ItemProperty $run -Name $_ }
Get-ScheduledTask | ? TaskName -like 'OneDrive*' | Disable-ScheduledTask -ErrorAction Continue | Out-Null
SetV 'HKLM:\SOFTWARE\Policies\Microsoft\Edge' 'StartupBoostEnabled' 0
SetV 'HKLM:\SOFTWARE\Policies\Microsoft\Edge' 'BackgroundModeEnabled' 0
SetV 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\CloudContent' 'DisableWindowsConsumerFeatures' 1
SetV 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\DataCollection' 'AllowTelemetry' 1
$v='HKCU:\Software\Microsoft\Windows\CurrentVersion'
SetV "$v\Explorer\VisualEffects" 'VisualFXSetting' 2
SetV "$v\Themes\Personalize" 'EnableTransparency' 0
SetV 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\Windows Feeds' 'EnableFeeds' 0
SetV "$v\Search" 'SearchboxTaskbarMode' 0
SetV "$v\Explorer\Advanced" 'ShowTaskViewButton' 0
SetV "$v\Explorer\Advanced" 'ShowCortanaButton' 0
SetV "$v\Explorer\Advanced\People" 'PeopleBand' 0
SetV 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\Explorer' 'HideSCAMeetNow' 1
Stop-Process -Name explorer -Force; Start-Sleep 6; if(-not (Get-Process explorer -ErrorAction SilentlyContinue)){ Start-Process explorer }
Start-Sleep 12
"== after"; powercfg /getactivescheme; "hiberfil " + (Test-Path C:\hiberfil.sys)
Get-Service WSearch,SysMain,DiagTrack | % { "$($_.Name) $($_.Status) $($_.StartType)" }
"OneDrive tasks not disabled: " + @(Get-ScheduledTask | ? { $_.TaskName -like 'OneDrive*' -and $_.State -ne 'Disabled' }).Count
"Run: " + ((Get-Item $run).Property -join ', ')
1..4 | % { $d=(Get-CimInstance Win32_PerfFormattedData_PerfDisk_PhysicalDisk -Filter "Name='_Total'").PercentDiskTime; $c=(Get-CimInstance Win32_Processor | measure LoadPercentage -Average).Average; "disk $d% cpu $c%"; Start-Sleep 2 }
"free RAM MB: " + [math]::Round((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory/1KB)
"explorer: " + [bool](Get-Process explorer -ErrorAction SilentlyContinue)
"ESET exe exists: " + (Test-Path 'C:\Program Files\ESET\ESET Security\ecmds.exe')
