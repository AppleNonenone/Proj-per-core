' Starts the APEX remote assistant with no console window (double-click it or make a shortcut).
' If the virtual environment is missing it shows the setup window once, then continues.
' Errors are written to apex_remote.log.
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
folder = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = folder
pyw = folder & "\.venv\Scripts\pythonw.exe"
If Not fso.FileExists(pyw) Then
    shell.Run """" & folder & "\run.bat"" setup", 1, True
End If
If fso.FileExists(pyw) Then
    shell.Run """" & pyw & """ main.py --mode remote", 0, False
End If
