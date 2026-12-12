Option Explicit
Dim fso, shell, folder, result
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
folder = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = folder
result = shell.Run("powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & folder & "\start.ps1""", 0, True)
If result <> 0 Then MsgBox "Could not open PaperTrade. Run start.bat for details.", vbExclamation, "PaperTrade Pro"
