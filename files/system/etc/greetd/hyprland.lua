-- Minimal Hyprland session that only hosts gtkgreet for greetd.

hl.bind("ALT + Q", hl.dsp.window.close())

hl.config({
	general = {
		gaps_in = 0,
		gaps_out = 0,
	},

	debug = {
		enable_stdout_logs = false,
	},

	misc = {
		force_default_wallpaper = 0,
		disable_hyprland_logo = true,
		disable_splash_rendering = true,
		middle_click_paste = false,
		enable_anr_dialog = false,
	},

	animations = {
		enabled = false,
	},
})

-- Close the compositor once gtkgreet exits, so greetd can start the
-- selected session. hyprctl dispatch takes a Lua dispatcher expression.
hl.on("hyprland.start", function()
	hl.exec_cmd("gtkgreet; hyprctl dispatch 'hl.dsp.exit()'")
end)
