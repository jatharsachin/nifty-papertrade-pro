Option Explicit
Dim fso, shell, folder, result
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
folder = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = folder
result = shell.Run("powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & folder & "\start.ps1"" -Stop", 0, True)
If result <> 0 Then
    MsgBox "Cannot verify or stop the PaperTrade server. No other application was stopped.", vbExclamation, "PaperTrade Pro"
Else
    MsgBox "PaperTrade server is stopped.", vbInformation, "PaperTrade Pro"
End If
