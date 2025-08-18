-- ChronoFrame Media Organizer
-- Date: 2024-08-30
-- This AppleScript organizes your original media files (photos, videos, and audio) into a structured folder hierarchy based on their creation date.
-- Files are sorted into folders following the format: YYYY > YYYYMMDD > TYPE (e.g., Video, Photo, or Audio).
-- Made with love and ChatGPT (v4) on 2024-08-30.
-- Author: JCS

-- Function to select a folder
on selectFolder(promptMessage)
	set chosenFolder to choose folder with prompt promptMessage
	return POSIX path of chosenFolder
end selectFolder

-- Function to determine the type based on the file extension
on determineType(fileName)
	set fileExtension to do shell script "echo " & quoted form of fileName & " | awk -F. '{print $NF}' | tr '[:upper:]' '[:lower:]'"
	
	if fileExtension is in {"jpg", "jpeg", "png", "heic", "gif", "tiff", "bmp", "raw", "cr2", "nef", "orf", "sr2"} then
		return "Photo"
	else if fileExtension is in {"mp4", "mov", "avi", "mkv", "wmv", "flv", "m4v"} then
		return "Video"
	else if fileExtension is in {"mp3", "wav", "aiff", "flac", "aac", "ogg", "wma"} then
		return "Audio"
	else
		return "Other"
	end if
end determineType

-- Main script
set sourceDir to selectFolder("Select the source directory:")
set targetDir to selectFolder("Select the target directory:")

-- Get all files from the source directory recursively
set allFiles to paragraphs of (do shell script "find " & quoted form of sourceDir & " -type f")

set createdDirs to {}
set fileCounter to 0
set totalFiles to count of allFiles

repeat with filePath in allFiles
	set fileCounter to fileCounter + 1
	set fileName to do shell script "basename " & quoted form of filePath
	
	-- Determine the creation date
	set creationDate to do shell script "stat -f '%SB' -t '%Y%m%d' " & quoted form of filePath
	set yearFolder to text 1 thru 4 of creationDate
	set dateFolder to creationDate
	
	-- Determine file type
	set fileType to determineType(fileName)
	
	-- Set target path based on file type
	if fileType is "Other" then
		-- Place non-media files directly in the YYYYMMDD folder
		set targetPath to targetDir & "/" & yearFolder & "/" & dateFolder & "/"
	else
		-- Otherwise, place in YYYYMMDD/TYPE folder
		set targetPath to targetDir & "/" & yearFolder & "/" & dateFolder & "/" & fileType & "/"
	end if
	
	-- Create the target directories if they do not exist
	if targetPath is not in createdDirs then
		do shell script "mkdir -p " & quoted form of targetPath
		set end of createdDirs to targetPath
	end if
	
	-- Copy the file
	do shell script "rsync -ahP " & quoted form of filePath & " " & quoted form of targetPath
	
	-- Print progress to Script Editor's result window
	log "Processing file " & fileCounter & " of " & totalFiles & ": " & fileName
end repeat

-- Display a simplified summary of the operation
set totalDirs to count of createdDirs
set summaryMessage to "Total directories created: " & totalDirs & linefeed & "Total files processed: " & totalFiles
