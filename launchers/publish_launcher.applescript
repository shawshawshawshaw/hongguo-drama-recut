-- 视频一键发布：导入/扫码登录平台，或选输出文件夹发布到 抖音、快手、视频号（在终端里运行，可看进度）
-- 使用前：把 /path/to/hongguo-drama-recut 替换为你的仓库绝对路径
on run
	set projectDir to "/path/to/hongguo-drama-recut"
	set py to "python3 " & quoted form of (projectDir & "/发布.py")
	set act to choose from list {"发布视频", "从我的Chrome导入登录", "扫码登录平台"} with prompt "要做什么？" default items {"发布视频"} with title "视频一键发布"
	if act is false then return
	set act to item 1 of act
	if act is "从我的Chrome导入登录" then
		set cmd to py & " import"
	else if act is "扫码登录平台" then
		set plats to choose from list {"抖音", "快手", "视频号", "番茄（红果推广）"} with prompt "登录哪些平台（可多选，扫码后关掉浏览器窗口）：" default items {"番茄（红果推广）"} with multiple selections allowed
		if plats is false then return
		set names to ""
		repeat with x in plats
			set x to x as text
			if x starts with "番茄" then set x to "番茄"
			set names to names & " " & x
		end repeat
		set cmd to py & " login" & names
	else
		set f to choose folder with prompt "选择要发布的文件夹（红果：workspace 下的 剧名_推广）" default location (POSIX file (projectDir & "/workspace/"))
		set plats to choose from list {"抖音", "快手", "视频号"} with prompt "发布到哪些平台（可多选）：" default items {"抖音", "快手", "视频号"} with multiple selections allowed
		if plats is false then return
		set AppleScript's text item delimiters to " "
		set cmd to py & " " & quoted form of (POSIX path of f) & " " & (plats as text)
	end if
	tell application "Terminal"
		activate
		do script cmd
	end tell
end run
