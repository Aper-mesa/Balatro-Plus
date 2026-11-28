_RELEASE_MODE = true
_DEMO = false

function love.conf(t)
    if os.getenv("BALATRO_HEADLESS") == "1" then
        t.identity = "BalatroPlus-Headless"
        t.window = false
        for _, module in ipairs({"window","graphics","audio","mouse","keyboard","joystick","touch","video"}) do
            t.modules[module] = false
        end
        return
    end
	t.console = not _RELEASE_MODE
	t.title = 'Balatro'
	t.window.width = 0
    t.window.height = 0
	t.window.minwidth = 100
	t.window.minheight = 100
end 
