local AI = {active = false}
local V = require "engine/ai_table"
AI.table_view = V
local worker, requests, responses, stopping
local serial = 0
local frame, gesture, capture, plan, notice, notice_until

function AI.at_win()
    return type(G.OVERLAY_MENU) == "table" and G.OVERLAY_MENU.ai_win
end

function AI.result(status)
    return string.format("%s | Ante %d | Round %d | Score %s | Hands played %d | Cards discarded %d | Money $%s",
        status, G.GAME.round_resets.ante, G.GAME.round, tostring(G.GAME.chips),
        G.GAME.hands_played or 0, G.GAME.round_scores.cards_discarded.amt or 0, tostring(G.GAME.dollars))
end

local function message(text)
    notice, notice_until = text, love.timer.getTime() + 4
end

function AI.playable()
    return (G.STAGE == G.STAGES.RUN or G.STAGE == G.STAGES.MAIN_MENU) and G.STATE ~= G.STATES.SPLASH
        and not G.debug_tools
end

local function cancel_press()
    local c = G.CONTROLLER
    c.L_cursor_queue = nil
    c.cursor_down.handled, c.cursor_up.handled = true, true
    c.cursor_down.target, c.is_cursor_down = nil, false
    if c.dragging.target then
        c.dragging.target:stop_drag()
        c.dragging.target.states.drag.is = false
        c.dragging.target = nil
    end
end

function AI.stop()
    if not AI.active then return end
    AI.active = false
    stopping:push(true)
    if gesture and gesture.held then cancel_press() end
    frame, gesture, capture, plan, V.words, V.captions = nil, nil, nil, nil, nil, nil
    love.mouse.setVisible(G.CONTROLLER.HID.mouse)
end

function AI.shutdown()
    AI.stop()
    if worker then worker:wait() end
end

function AI.toggle()
    if AI.active then AI.stop(); return end
    if not AI.playable() or G.screenwipe then
        message("AI / MCP: wait for the game screen")
        return
    end
    local c = G.CONTROLLER
    if (worker and worker:isRunning()) or c.is_cursor_down or next(c.held_keys) or next(c.held_buttons) then
        message("AI / MCP: try again in a moment")
        return
    end
    requests, responses, stopping = love.thread.newChannel(), love.thread.newChannel(), love.thread.newChannel()
    if AI.headless then
        AI.active, AI.x, AI.y = true, -100, -100
        return requests, responses
    end
    worker = love.thread.newThread("engine/ai_bridge.lua")
    serial = serial + 1
    local session = string.format("%d-%.0f-%d", os.time(), love.timer.getTime()*1000000, serial)
    worker:start(session, requests, responses, stopping)
    AI.x, AI.y = love.mouse.getPosition()
    G.CONTROLLER:set_HID_flags("mouse")
    love.mouse.setVisible(false)
    AI.active = true
    notice = nil
end

function AI.thread_error(thread)
    if thread ~= worker then return false end
    AI.stop()
    message("AI / MCP: could not use the balatro-ai save folder")
    return true
end

-- Only physical input goes through the event pump. F8 always belongs to the player.
function AI.owns_event(name, key)
    if not AI.active or AI.at_win() then return false end
    if (name == "keypressed" or name == "keyreleased") and key == "f8" then return false end
    return name:match("^mouse") or name:match("^touch") or name:match("^gamepad")
        or name:match("^joystick") or name:match("^key") or name:match("^text") or name == "wheelmoved"
end

local function same_view(view)
    local w, h = love.graphics.getDimensions()
    return view.state == G.STATE and view.overlay == G.OVERLAY_MENU and view.run == G.GAME
        and view.w == w and view.h == h and not G.screenwipe
end

local function finish(status)
    gesture = nil
    if status == "ok" and plan then return end
    plan = nil
    responses:push({status = status})
end

local function target_gesture(view, target, kind, expires)
    local x, y = V.point(target)
    if not x then finish("unavailable"); return end
    gesture = {view = view, target = target, kind = kind, expires = expires, phase = "move", elapsed = 0,
        button = V.action(target), sx = AI.x, sy = AI.y, x = x, y = y}
end

-- A hand command is a sequence of real clicks tied to the observed card
-- objects. Never submit unless the resulting highlights match the entire request.
local function hand_plan(req, view)
    if G.STATE ~= G.STATES.SELECTING_HAND or G.OVERLAY_MENU or not req.arg:match("^%d[%d,]*$") then
        finish("unavailable"); return
    end
    local wanted, order, clicks = {}, {}, {}
    for index in req.arg:gmatch("%d+") do
        local card = view.targets["hand" .. index]
        if not card or wanted[card] or card.area ~= G.hand then finish("unavailable"); return end
        wanted[card] = true
        order[#order+1] = card
    end
    if #order < 1 or #order > math.min(5, G.hand.config.highlighted_limit) then finish("unavailable"); return end
    for _, card in ipairs(G.hand.highlighted) do
        if not wanted[card] then clicks[#clicks+1] = card end
    end
    for _, card in ipairs(order) do
        if not card.highlighted then clicks[#clicks+1] = card end
    end
    plan = {view = view, clicks = clicks, order = order, button = req.kind .. "_selected", expires = req.expires}
end

local function advance_plan()
    if not same_view(plan.view) or os.time() > plan.expires then finish("view_changed"); return end
    local card = table.remove(plan.clicks, 1)
    if card then
        if card.area ~= G.hand then finish("view_changed"); return end
        target_gesture(plan.view, card, "click", plan.expires)
        return
    end
    if #G.hand.highlighted ~= #plan.order then finish("selection_changed"); return end
    for _, expected in ipairs(plan.order) do
        if expected.area ~= G.hand or not expected.highlighted then finish("selection_changed"); return end
    end
    local p = plan
    plan = nil
    for _, node in ipairs(G.DRAW_HASH) do
        if V.action(node) == p.button then
            target_gesture(p.view, node, "click", p.expires)
            return
        end
    end
    finish("unavailable")
end

-- Move, press and release on separate rendered frames. The controller resolves
-- hover, collision, locked buttons, drag targets and card clicks as for a mouse.
local function advance(dt)
    local g = gesture
    if AI.headless and g.phase == "move" then
        if not same_view(g.view) or not V.point(g.target) or (g.button and V.action(g.target) ~= g.button) then
            finish("view_changed"); return
        end
        if g.dest then
            local area = g.target.area
            local src, dst
            for i, card in ipairs(area.cards) do
                if card == g.target then src = i end
                if card == g.dest then dst = i end
            end
            if not src or not dst then finish("unavailable"); return end
            table.insert(area.cards, dst, table.remove(area.cards, src))
            area:set_ranks()
            area:align_cards()
        else
            g.target:click()
        end
        g.phase, g.elapsed = "settle", 1
    end
    if g.phase == "settle" then
        g.elapsed = g.elapsed + dt
        if g.elapsed >= 0.35 then
            if g.input then
                local hook = G.CONTROLLER.text_input_hook
                if not hook or g.target.REMOVED or not g.target.children[1] or hook ~= g.target.children[1].children[1] then
                    finish("unavailable"); return
                end
                local field = hook.config.ref_table
                if #g.input > field.max_length then finish("unavailable"); return end
                for i = 1, field.max_length do G.FUNCS.text_input_key({key = "right"}) end
                for i = 1, field.max_length do G.FUNCS.text_input_key({key = "backspace"}) end
                for char in g.input:gmatch(".") do
                    G.FUNCS.text_input_key({key = char == " " and "space" or char})
                end
                G.FUNCS.text_input_key({key = "return"})
            end
            finish("ok")
        end
        return
    end
    if not same_view(g.view) or os.time() > g.expires then
        if g.held then cancel_press() end
        finish("view_changed")
        return
    end
    g.elapsed = g.elapsed + dt
    if g.phase == "move" or g.phase == "drag" then
        local t = math.min(1, g.elapsed / (g.phase == "drag" and 0.32 or 0.16))
        AI.x = g.sx + (g.x - g.sx)*t
        AI.y = g.sy + (g.y - g.sy)*t
        if t == 1 then
            if g.phase == "drag" then g.phase = "release"
            else g.phase = "press" end
            g.elapsed = 0
        end
    elseif g.phase == "press" then
        local hit = G.CONTROLLER.hovering.target
        if g.target and hit ~= g.target and not (hit and hit.config and hit.config.button_UIE == g.target) then
            finish("view_changed")
            return
        end
        if g.button and V.action(g.target) ~= g.button then finish("unavailable"); return end
        if G.CONTROLLER.locks.frame or (G.CONTROLLER.locked and not G.SETTINGS.paused) then
            finish("busy")
            return
        end
        love.mousepressed(AI.x, AI.y, 1, false)
        g.held = true
        if g.kind == "drag" then
            g.sx, g.sy, g.x, g.y = AI.x, AI.y, g.tx, g.ty
            g.phase = "drag"
        else
            g.phase = g.held and "release" or "settle"
        end
        g.elapsed = 0
    elseif g.phase == "release" then
        love.mousereleased(AI.x, AI.y, 1)
        if G.CONTROLLER.is_cursor_down then
            cancel_press()
            finish("busy")
            return
        end
        g.held, g.phase, g.elapsed = false, "settle", 0
    end
end

function AI.update(dt)
    if not AI.active then return end
    if not AI.playable() then AI.stop(); return end
    if AI.at_win() then
        love.mouse.setVisible(true)
        local req = requests:pop()
        if capture or (req and req.kind == "state") then
            responses:push({text = AI.result("Won ante 8. Only the player can continue into Endless.")})
        elseif gesture or plan or req then
            responses:push({status = "awaiting_player"})
        end
        capture, frame, gesture, plan, V.words, V.captions = nil, nil, nil, nil, nil, nil
        return
    end
    if love.window.isMinimized() then
        if capture or gesture or plan or requests:pop() then
            if gesture and gesture.held then cancel_press() end
            finish("minimized")
        end
        capture, frame, V.words = nil, nil, nil
        return
    end
    if frame and not same_view(frame) then frame = nil end
    if gesture then advance(dt); return end
    if plan then advance_plan(); return end
    local req = requests:pop()
    if not req then return end
    if os.time() > req.expires then finish("expired"); return end
    if req.kind == "state" then
        req.first_sample = love.timer.getTime()
        capture = req
    elseif not frame or req.frame ~= frame.id then
        finish("view_changed")
    elseif req.arg then
        local view = frame
        frame = nil
        if not view.targets then finish("view_changed"); return end
        if req.kind == "play" or req.kind == "discard" then
            hand_plan(req, view)
        elseif req.kind == "adjust" or req.kind == "write" then
            local key, value = req.arg:match("^([%w_]+),(.*)$")
            local target = view.targets[key]
            if not target or not V.point(target) then finish("unavailable"); return end
            if req.kind == "adjust" then
                local n = tonumber(value)
                if V.action(target) ~= "slider" or not n then finish("unavailable"); return end
                local s = target.children[1].config.ref_table
                if n < s.min or n > s.max or s.max == s.min then finish("unavailable"); return end
                G.FUNCS.slider_descreet(target, (n - s.ref_table[s.ref_value])/(s.max-s.min))
                if s.callback then G.FUNCS[s.callback](s) end
                finish("ok")
            else
                if V.action(target) ~= "select_text_input" or #value % 2 ~= 0 or value:find("[^%x]") then finish("unavailable"); return end
                local input = value:gsub("%x%x", function(pair) return string.char(tonumber(pair,16)) end)
                if input:find("[^ -~]") then finish("unavailable"); return end
                target_gesture(view, target, "click", req.expires)
                if gesture then gesture.input = input end
            end
        elseif req.kind == "reorder" then
            local src, dst = req.arg:match("^(%w+),(%w+)$")
            local a, b = view.targets[src], view.targets[dst]
            if not a or not b or a == b or not a.area or a.area ~= b.area
                or (a.area ~= G.hand and a.area ~= G.jokers and a.area ~= G.consumeables) then
                finish("unavailable"); return
            end
            local tx, ty = V.point(b)
            if not tx then finish("unavailable"); return end
            target_gesture(view, a, "drag", req.expires)
            if gesture then gesture.tx, gesture.ty, gesture.dest = tx, ty, b end
        else
            target_gesture(view, view.targets[req.arg], "click", req.expires)
        end
    else
        finish("unavailable")
    end
end

function AI.before_draw()
    if AI.headless then
        if capture then V.words, V.captions = {}, {} end
        return
    end
    if capture and love.timer.getTime() >= (capture.sample_at or 0) then V.words, V.captions = {}, {} end
end

function AI.draw()
    -- G:update can change stage between input and rendering.
    if AI.active and not AI.playable() then AI.stop() end
    if not AI.active and not (notice and love.timer.getTime() < notice_until) then return end
    local lg = love.graphics
    lg.push("all")
    lg.origin()
    local text = AI.active and (AI.at_win() and "AI finished / Player: choose Endless to continue" or "AI / MCP    F8: Stop") or notice
    lg.setColor(0.08, 0.09, 0.10, 0.9)
    lg.rectangle("fill", 4, 4, lg.getFont():getWidth(text) + 14, lg.getFont():getHeight() + 6, 4)
    lg.setColor(1, 1, 1, 1)
    lg.print(text, 11, 7)
    if AI.active and not AI.at_win() then
        lg.setColor(0, 0, 0, 1)
        lg.setLineWidth(4)
        lg.circle("line", AI.x, AI.y, 7)
        lg.setColor(0.3, 1, 0.82, 1)
        lg.setLineWidth(2)
        lg.circle("line", AI.x, AI.y, 7)
    end
    lg.pop()
    AI.after_layout()
end

function AI.after_layout()
    if capture and not AI.at_win() then
        local req = capture
        if os.time() > req.expires then capture, V.words = nil, nil; finish("busy"); return end
        if not V.words then return end
        -- Wait inside the tool across dealing, scoring and screen transitions.
        if G.screenwipe or G.CONTROLLER.locks.frame or
            (not G.SETTINGS.paused and (G.CONTROLLER.locked or G.STATE == G.STATES.HAND_PLAYED
            or G.STATE == G.STATES.DRAW_TO_HAND or G.STATE == G.STATES.NEW_ROUND)) then
            V.words = nil
            return
        end
        capture = nil
        if G.screenwipe then finish("busy"); return end
        local w, h = lg.getDimensions()
        frame = {id = req.id, state = G.STATE, overlay = G.OVERLAY_MENU, run = G.GAME, w = w, h = h}
        local text = V.snapshot(frame)
        V.words, V.captions = nil, nil
        local layout = text:match("^(.-)Table text:")
        if not V.ready(frame.targets, req.first_sample) or req.layout ~= layout then
            req.sample_at = love.timer.getTime() + (AI.headless and 0 or 0.18)
            req.layout, capture, frame = layout, req, nil
            return
        end
        responses:push({text = text})
    end
end

return AI
