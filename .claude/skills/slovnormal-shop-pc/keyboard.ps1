# Shop PC, in the signed-in user's session: the keyboard, Slovak first and English added.
# Sent after settings-lib.ps1 (the contract) by run-settings.sh. ASCII only (Windows PowerShell 5.1).
$sk = '041B:0000041B'
$en = '0409:00000409'
$toggle = 'HKCU:\Keyboard Layout\Toggle'
$preload = 'HKCU:\Keyboard Layout\Preload'
$signInPreload = 'Registry::HKEY_USERS\.DEFAULT\Keyboard Layout\Preload'
$desktopKey = 'HKCU:\Control Panel\Desktop'

function Get-Languages {
    # Plain copies: the script changes the real objects' lists later
    foreach ($language in (Get-WinUserLanguageList)) {
        @{ tag = "$($language.LanguageTag)"; inputMethods = @(foreach ($tip in $language.InputMethodTips) { "$tip" }) }
    }
}

function Get-InputOverride { "$((Get-WinDefaultInputMethodOverride).InputMethodTip)" }

function Get-DisplayLanguage {
    # What decides it: the override, else the preferred list. Compared before and after, never changed.
    $preferred = Get-RegValue $desktopKey 'PreferredUILanguages'
    return "override '$(Get-WinUILanguageOverride)', preferred '$($preferred.value -join ',')'"
}

if ($ShopMode -cne 'keyboard') { Exit-Unchanged 'choice' 'it must be keyboard' }
if ($ShopText) { Exit-Unchanged 'text' 'only the background takes one' }

$values = @(
    # Left Alt+Shift switches the language, nothing switches the layout; Win+Space always works
    @($toggle, 'Hotkey', '1', 'String'),
    @($toggle, 'Language Hotkey', '1', 'String'),
    @($toggle, 'Layout Hotkey', '3', 'String')
)
try {
    $old = @(Get-Languages)
    $display = Get-DisplayLanguage
    $snapshot = [ordered]@{
        format = 1
        languages = $old
        inputOverride = Get-InputOverride
        uiLanguageOverride = "$(Get-WinUILanguageOverride)"
        registry = @(
            foreach ($item in $values) { Get-RegValue $item[0] $item[1] }
            Get-RegValue $preload '1'
            Get-RegValue $signInPreload '1'
            Get-RegValue $desktopKey 'PreferredUILanguages'
        )
    }
} catch { Exit-Unchanged 'snapshot' $_ }
if (-not $old.Count -or $old[0].tag -notmatch '^sk(-SK)?$') {
    Exit-Unchanged 'first language' ('Slovak is not first in the language list. Moving it there could change ' +
        'the display language: ask the owner')
}
try { $file = Save-Snapshot 'keyboard' $snapshot } catch { Exit-Unchanged 'snapshot' $_ }
"snapshot: $file"

Invoke-Apply 'language list' {
    $current = @(foreach ($language in (Get-WinUserLanguageList)) { $language })
    $list = New-WinUserLanguageList -Language 'en-US'
    $english = $list[0]
    $list.Clear()
    foreach ($language in $current) {
        if ($language.LanguageTag -eq 'en-US') { $english = $null }
        $list.Add($language)
    }
    if ($english) { $list.Add($english) }
    [void]$list[0].InputMethodTips.Remove($sk)
    $list[0].InputMethodTips.Insert(0, $sk)
    foreach ($language in $list) {
        if ($language.LanguageTag -eq 'en-US' -and -not $language.InputMethodTips.Contains($en)) {
            $language.InputMethodTips.Add($en)
        }
    }
    # Its warning is about a changed display language: the read-back below checks that it was not
    Set-WinUserLanguageList -LanguageList $list -Force -WarningAction SilentlyContinue
}
Invoke-Apply 'default input' { Set-WinDefaultInputMethodOverride -InputTip $sk }
Set-RegValues $values

Write-Result 'language list' {
    $now = @(Get-Languages)
    $wanted = @($old | ForEach-Object { $_.tag })
    if ($wanted -notcontains 'en-US') { $wanted += 'en-US' }
    $tags = @($now | ForEach-Object { $_.tag })
    if (($tags -join ' ') -ne ($wanted -join ' ')) { "it is $($tags -join ' ')" }
    if (-not $now.Count -or $now[0].inputMethods[0] -ne $sk) { "the first keyboard is not $sk" }
    foreach ($language in $now) {
        if ($language.tag -eq 'en-US' -and $language.inputMethods -notcontains $en) { "en-US has no $en" }
        foreach ($before in $old) {
            if ($before.tag -ne $language.tag) { continue }
            foreach ($tip in $before.inputMethods) {
                if ($language.inputMethods -notcontains $tip) { "$($language.tag) lost $tip" }
            }
        }
    }
}
Write-Result 'default input' {
    $now = Get-InputOverride
    if ($now -ne $sk) { "it is '$now'" }
}
Write-Result 'display language unchanged' {
    $now = Get-DisplayLanguage
    if ($now -cne $display) { "it was $display and is $now" }
}
Write-RegResults $values
Write-Result 'keyboard Preload 1' {
    # Windows writes it a moment after the list
    for ($try = 0; $try -lt 15; $try++) {
        $now = "$((Get-RegValue $preload '1').value)"
        if ($now -eq '0000041b') { return }
        Start-Sleep 1
    }
    "it is '$now'"
}
Write-Result 'sign-in screen keyboard read' {
    $script:signIn = Get-RegValue $signInPreload '1'
    if (-not $script:signIn.exists) { 'it is absent' }
}
"info: sign-in screen keyboard: $($signIn.value)"
if ($signIn.value -ne '0000041b') { 'WARNING: the sign-in screen does not start with the Slovak keyboard. Tell the owner.' }
Exit-WithResult
