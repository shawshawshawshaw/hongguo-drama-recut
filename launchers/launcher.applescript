-- 红果推广生成器：自动找剧（番茄达人中心最新上架 → 下载 → 申请别名 → 出片 → 审核通过后发视频号/快手 → 回填）
--               或 手动选剧集文件夹出片。在终端里运行（可看进度）
-- 使用前：把 /path/to/hongguo-drama-recut 替换为你的仓库绝对路径
on run
	set projectDir to "/path/to/hongguo-drama-recut"
	set py to "python3 "
	set autoPy to projectDir & "/auto.py"
	set enginePy to projectDir & "/engine.py"
	set multiPy to projectDir & "/multi.py"
	set act to choose from list {"自动找剧并推广", "查审核并发布回填", "手动选文件夹出片", "多版本剪辑（同一部剧出多条）"} with prompt "要做什么？" default items {"自动找剧并推广"} with title "红果推广生成器"
	if act is false then return
	set act to item 1 of act
	if act is "自动找剧并推广" then
		set n to text returned of (display dialog "这次处理几部剧？（从红果漫剧「最新上架」里挑没做过的）" default answer "1" with title "红果推广生成器")
		set g to choose from list {"女频", "男频", "全部"} with prompt "从哪个频道挑剧？" default items {"女频"} with title "红果推广生成器"
		if g is false then return
		set plats to choose from list {"视频号", "快手", "抖音"} with prompt "审核通过后发布到哪些平台（可多选）：" default items {"视频号", "快手"} with multiple selections allowed with title "红果推广生成器"
		if plats is false then return
		set AppleScript's text item delimiters to ","
		set cmd to py & quoted form of autoPy & " run " & quoted form of n & " " & quoted form of ("--频道=" & (item 1 of g)) & " " & quoted form of ("--平台=" & (plats as text))
	else if act starts with "多版本剪辑" then
		set f to choose folder with prompt "选择剧集视频所在的文件夹"
		set t to text returned of (display dialog "剧名：" default answer "" with title "多版本剪辑")
		if t is "" then return
		set a to text returned of (display dialog "别名（所有版本共用一个）：" default answer "" with title "多版本剪辑")
		if a is "" then return
		set n to text returned of (display dialog "生成几个版本？（1～20）" default answer "3" with title "多版本剪辑")
		set cmd to py & quoted form of multiPy & " " & quoted form of (POSIX path of f) & " " & quoted form of t & " " & quoted form of a & " " & quoted form of n
	else if act is "查审核并发布回填" then
		set cmd to py & quoted form of autoPy & " check"
	else
		set f to choose folder with prompt "选择剧集视频所在的文件夹"
		set t to text returned of (display dialog "剧名：" default answer "" with title "红果推广生成器")
		if t is "" then return
		set a to text returned of (display dialog "已审核通过的别名（没有就留空，AI 分析完会给候选让你选，再出片）：" default answer "" with title "红果推广生成器")
		set cmd to py & quoted form of enginePy & " " & quoted form of (POSIX path of f) & " " & quoted form of t & " " & quoted form of a
		if a is not "" then
			set b to button returned of (display dialog "别名「" & a & "」已审核通过：出片后要自动发布到抖音、快手、视频号吗？" buttons {"只生成", "生成并发布"} default button "生成并发布" with title "红果推广生成器")
			if b is "生成并发布" then set cmd to cmd & " --publish"
		end if
	end if
	tell application "Terminal"
		activate
		do script cmd
	end tell
end run
