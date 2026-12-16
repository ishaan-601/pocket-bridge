Set fso = CreateObject("Scripting.FileSystemObject")
Set WshShell = CreateObject("WScript.Shell")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
logsDir = baseDir & "\logs"
If Not fso.FolderExists(logsDir) Then fso.CreateFolder(logsDir)
WshShell.CurrentDirectory = baseDir
cmd = "cmd /c """"" & baseDir & "\.venv\Scripts\python.exe"" -m pocket_bridge >> """ & logsDir & "\bridge.log"" 2>&1"""
WshShell.Run cmd, 0, False
