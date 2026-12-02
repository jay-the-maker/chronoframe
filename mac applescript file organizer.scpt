-- ChronoFrame
-- Capture-date media organizer for macOS.
-- The filing rules live in the Python package next to this script (chronoframe/).
-- This file only asks for the folders and runs: python3 -m chronoframe
-- Author: JCS. Capture-date behavior added 2026.
--
-- Dates come from EXIF DateTimeOriginal, then QuickTime CreateDate, then a
-- Google Takeout photoTakenTime. The file's birth time and mtime are not used.
-- The run copies. It does not move, delete, or overwrite.

on repoDir()
	set scriptPath to POSIX path of (path to me)
	return do shell script "dirname " & quoted form of scriptPath
end repoDir

on pythonReady()
	try
		do shell script "PATH=/opt/homebrew/bin:/usr/local/bin:$PATH /usr/bin/env python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)'"
		return true
	on error
		display dialog "ChronoFrame needs Python 3.9 or newer on PATH (python3). This script does not install software. Install Python, then run it again." buttons {"OK"} default button 1 with icon stop
		return false
	end try
end pythonReady

if pythonReady() is false then
	return
end if

try
	set sourceDir to POSIX path of (choose folder with prompt "Select the source folder (originals stay here):")
	set targetDir to POSIX path of (choose folder with prompt "Select the target folder (copies only):")
	set choice to button returned of (display dialog "ChronoFrame copies media by capture date. Nothing is moved, deleted, or overwritten." buttons {"Cancel", "Dry Run", "Copy"} default button "Copy" cancel button "Cancel")
on error number -128
	return
end try

set repo to repoDir()
set summaryFile to do shell script "mktemp /tmp/chronoframe.XXXXXX"
set command to "cd " & quoted form of repo & " && PATH=/opt/homebrew/bin:/usr/local/bin:$PATH PYTHONPATH=" & quoted form of repo & " /usr/bin/env python3 -m chronoframe --source " & quoted form of sourceDir & " --target " & quoted form of targetDir
if choice is "Dry Run" then
	set command to command & " --dry-run"
end if
-- Always keep the summary. A non-zero Python status still leaves the text for the dialog.
do shell script command & " > " & quoted form of summaryFile & " 2>&1; true"
set output to do shell script "cat " & quoted form of summaryFile
if output is "" then
	set output to "ChronoFrame finished without a summary. See the target/_admin/chronoframe folder."
end if
display dialog output buttons {"OK"} default button 1
