' Portable zero-console launcher for Windows (double-click to start without a black window)
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
pythonw = baseDir & "\.venv\Scripts\pythonw.exe"
entry = baseDir & "\run.py"

If Not fso.FileExists(pythonw) Then
    pythonw = "pythonw.exe"
End If

shell.CurrentDirectory = baseDir
shell.Run """" & pythonw & """ """ & entry & """", 0, False
