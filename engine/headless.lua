-- Text runtime. Native window, graphics, audio and input modules are disabled in
-- conf.lua. Shared UI constructors only need dimensions and text measurements.
local H = {}
local function noop() end
local function dimensions() return 1280, 720 end
local function offscreen() return -100, -100 end
local function disabled() return false end
local descriptor = {set = noop, release = noop, setViewport = noop, setFilter = noop, getDimensions = dimensions}
local function resource() return descriptor end
local function font(file, size)
    local raster = love.font.newRasterizer(file, size)
    local widths = {}
    return {
        getWidth = function(_, str)
            local total = 0
            for _, c in utf8.chars(tostring(str)) do
                if not widths[c] then widths[c] = raster:getGlyphData(c):getAdvance() end
                total = total + widths[c]
            end
            return total
        end,
        getHeight = function() return raster:getHeight() end,
    }
end
love.graphics = {getDimensions = dimensions, getWidth = function() return 1280 end,
    getHeight = function() return 720 end, newCanvas = resource, newQuad = resource,
    newShader = resource, newImage = resource, newText = resource, newFont = font,
    setDefaultFilter = noop, setLineStyle = noop}
love.window = {isMinimized = disabled, isOpen = disabled, getDesktopDimensions = dimensions,
    getDisplayCount = function() return 1 end, getFullscreenModes = function() return {{width=1280,height=720}} end,
    getMode = function() return 1280,720,{display=1} end, updateMode = noop, toPixels = function(n) return n end}
love.mouse = {getPosition = offscreen, setVisible = noop, isVisible = disabled}
love.keyboard = {isDown = disabled, setTextInput = noop}
love.joystick = {loadGamepadMappings = noop, getJoysticks = function() return {} end}

-- Visit the same public page tree as the window. In particular, only the top
-- deck back is a control, and a shop card's purchase buttons require selection.
local function layout()
    local view = BALATRO_AI.table_view
    local seen = {}
    G.DRAW_HASH = {}
    local function visit(node)
        if not node or seen[node] or node.REMOVED or not node.states.visible then return end
        seen[node] = true
        if node:is(UIBox) then
            visit(node.UIRoot)
        elseif node:is(UIElement) then
            if node.config.ai_private then return end
            if view.words and node.config.colour[4] > 0.01 then view.record(node) end
            G.DRAW_HASH[#G.DRAW_HASH+1] = node
            if node.UIT == G.UIT.O then visit(node.config.object) end
            for _, child in ipairs(node.children) do visit(child) end
        elseif node:is(CardArea) then
            if node == G.deck then visit(node.cards[1])
            else for _, card in ipairs(node.cards) do visit(card) end end
        elseif node:is(Card) then
            G.DRAW_HASH[#G.DRAW_HASH+1] = node
            visit(node.children.price)
            if node.highlighted then
                visit(node.children.buy_button)
                visit(node.children.buy_and_use_button)
                visit(node.children.use_button)
            end
        end
    end
    if G.OVERLAY_MENU then visit(G.OVERLAY_MENU); return end
    for _, box in ipairs(G.I.UIBOX) do
        if not box.parent and not box.attention_text then visit(box) end
    end
    for _, area in ipairs(G.I.CARDAREA) do
        if not area.parent and area ~= G.discard and area ~= G.play then visit(area) end
    end
end

local function tick()
    G.FRAMES.DRAW = G.FRAMES.DRAW + 1
    G:update(0.05)
end

local function result(status)
    local s = BALATRO_AI.run_stats()
    return status, string.format('{"ante":%d,"round":%d,"score":"%s","hands_played":%d,"cards_discarded":%d,"money":%s}',
        s.ante, s.round, tostring(s.score), s.hands, s.discarded, tostring(s.money))
end

function H.run()
    local ai = BALATRO_AI
    ai.headless = true
    local seed = os.getenv("BALATRO_RUN_SEED")
    if seed then math.randomseed(pseudohash(seed)) end
    G.F_SOUND_THREAD, G.F_HTTP_SCORES, G.F_RUMBLE = false, false, false
    G.F_EXTERNAL_LINKS, love.system.openURL = false, disabled
    G.F_MUTE, G.F_NO_SAVING = true, true
    G.FILE_HANDLER = {}
    G.ARGS.score_intensity = {earned_score=0, required_score=0}
    boot_timer, play_sound, modulate_sound, update_canvas_juice = noop, noop, noop, noop
    get_compressed, compress_and_save, remove_save = noop, noop, noop
    G.save_settings, G.save_progress, G.save_notify, G.save_metrics = noop, noop, noop, noop
    BP.PREVIEW.update = noop
    attention_text, Moveable.juice_up = noop, noop
    Particles.update, AnimatedSprite.animate = noop, noop
    Card.start_materialize = function(card)
        card.states.visible, card.states.hover.can, card.dissolve = true, true, 0
    end
    local flip = Card.flip
    Card.flip = function(card)
        flip(card)
        card.sprite_facing, card.flipping, card.pinch.x = card.facing, nil, false
        card.VT.w = card.T.w
    end
    G.F_LOCAL_CLIPBOARD, G.CLIPBOARD = true, ""
    G.SETTINGS.tutorial_complete, G.SETTINGS.reduced_motion, G.SETTINGS.screenshake = true, true, 0
    G:start_up()
    local stake = tonumber(os.getenv("BALATRO_RUN_STAKE")) or 1
    assert(stake >= 1 and stake <= 8 and stake == math.floor(stake), "Invalid stake")
    G:start_run({seed = seed, stake = stake})
    local abandoned
    local function leave_run() abandoned = true end
    G.FUNCS.go_to_menu, G.FUNCS.start_run, G.FUNCS.quit = leave_run, leave_run, leave_run
    local requests, responses = ai.toggle()
    local function exchange(id, command)
        if command == "endless" and ai.at_win() then
            G.FUNCS.continue_endless()
            command = "state"
        end
        local frame, op, arg = command:match("^(%x+) (%a+) ([%w_,%-]+)$")
        if command == "state" then op = "state" end
        if not op then return "error", "Invalid command" end
        local expires = os.time() + 40
        requests:push({id=id, frame=frame, kind=op, arg=arg, expires=expires})
        while os.time() <= expires do
            if abandoned then return result("abandoned") end
            if G.STATE == G.STATES.GAME_OVER or ai.at_win() then
                if ai.at_win() then ai.update(0) end
                requests:clear()
                responses:clear()
                return result(ai.at_win() and "won" or "lost")
            end
            ai.update(0.05)
            tick()
            ai.before_draw()
            -- A hand or shop transition may involve many engine callbacks. Only
            -- walk the UI when capturing a decision or resolving a named action.
            if op ~= "state" or ai.table_view.words then layout() end
            ai.after_layout()
            local reply = responses:pop()
            if reply then return reply.text and "state" or reply.status, reply.text or "" end
        end
        error("Game did not reach a decision")
    end
    return function()
        local line = io.read("*l")
        if not line then return 0 end
        local id, command = line:match("^(%x+) (.+)$")
        if not id or #line > 180 then return 1 end
        local status, body = exchange(id, command)
        io.stdout:write("BP1 ", id, " ", status, " ", love.data.encode("string","base64",body), "\n")
        io.stdout:flush()
    end
end
return H
