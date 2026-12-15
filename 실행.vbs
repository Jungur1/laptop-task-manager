Option Explicit

Dim fso, sh, appDir, scriptPath, pyw, candidate, localApp, pyRoot, subf
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")

appDir = fso.GetParentFolderName(WScript.ScriptFullName)
scriptPath = fso.BuildPath(appDir, "app.pyw")

pyw = ""
localApp = sh.ExpandEnvironmentStrings("%LOCALAPPDATA%")
pyRoot = fso.BuildPath(localApp, "Programs\Python")

If fso.FolderExists(pyRoot) Then
    For Each subf In fso.GetFolder(pyRoot).SubFolders
        candidate = fso.BuildPath(subf.Path, "pythonw.exe")
        If fso.FileExists(candidate) Then
            pyw = candidate
        End If
    Next
End If

If pyw = "" Then
    pyw = "pythonw.exe"
End If

sh.Run """" & pyw & """ """ & scriptPath & """", 0, False
