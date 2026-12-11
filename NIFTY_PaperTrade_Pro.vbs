Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
appDir = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = appDir

pythonw = appDir & "\.venv\Scripts\pythonw.exe"
If Not fso.FileExists(pythonw) Then
    MsgBox "Python virtual environment not found at " & pythonw, vbCritical, "NIFTY PaperTrade Pro"
    WScript.Quit 1
End If

' Check if port 8000 is already listening via PowerShell (hidden)
cmdCheck = "powershell -NoProfile -WindowStyle Hidden -Command ""try { $c = New-Object System.Net.Sockets.TcpClient('127.0.0.1', 8000); $c.Close(); exit 0 } catch { exit 1 }"""
isRunning = shell.Run(cmdCheck, 0, True)

If isRunning <> 0 Then
    shell.Run """" & pythonw & """ -m uvicorn app.main:app --host 127.0.0.1 --port 8000", 0, False
    WScript.Sleep 1800
End If

shell.Run "http://127.0.0.1:8000", 1, False
