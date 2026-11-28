local AI = {active = false}
local V = require "engine/ai_table"
AI.table_view = V
local worker, requests, responses, stopping
local serial = 0
local model_session, status_timer
local run_serial = 0
local frame, capture, notice, notice_until
local first_table

local function publish_log_run()
    -- Private routing for the local logger. Never include this in the model's table.
    love.filesystem.createDirectory("balatro-ai")
    local run = G.STAGE == G.STAGES.RUN and G.GAME.bp_log_run or "menu"
    local metadata = run ~= "menu" and (" "..G.GAME.pseudorandom.seed.." "..G.GAME.stake.." "..G.GAME.selected_back.effect.center.key) or ""
    return love.filesystem.write("balatro-ai/log-run", model_session.." "..run..metadata.."\n")
end

function AI.on_run_start()
    if AI.headless then return end
    if not G.GAME.bp_log_run then
        run_serial = run_serial + 1
        G.GAME.bp_log_run = string.format("%d-%.0f-%d", os.time(), love.timer.getTime()*1000000, run_serial)
    end
    if model_session and not publish_log_run() then AI.stop() end
end

function AI.at_win()
    return type(G.OVERLAY_MENU) == "table" and G.OVERLAY_MENU.ai_win
end

function AI.run_stats()
    if AI.at_win() and G.OVERLAY_MENU.ai_result then return G.OVERLAY_MENU.ai_result end
    return {ante=G.GAME.round_resets.ante, round=G.GAME.round, score=G.GAME.chips,
        hands=G.GAME.hands_played or 0, discarded=G.GAME.round_scores.cards_discarded.amt or 0,
        money=G.GAME.dollars}
end

function AI.result(status)
    local s = AI.run_stats()
    return string.format("%s | Ante %d | Round %d | Score %s | Hands played %d | Cards discarded %d | Money $%s",
        status, s.ante, s.round, tostring(s.score), s.hands, s.discarded, tostring(s.money))
end

local function message(text)
    notice, notice_until = text, love.timer.getTime() + 4
end

function AI.playable()
    return (G.STAGE == G.STAGES.RUN or G.STAGE == G.STAGES.MAIN_MENU) and G.STATE ~= G.STATES.SPLASH
        and not G.debug_tools
end

function AI.stop()
    if not AI.active then return end
    AI.active = false
    model_session = nil
    AI.waiting_for_player = nil
    stopping:push(true)
    frame, capture, V.words, V.captions = nil, nil, nil, nil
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
    -- An inactive previous session has already been signalled to stop. Let it finish
    -- removing its mailbox before starting another one in the same directory.
    if worker and worker:isRunning() then worker:wait() end
    requests, responses, stopping = love.thread.newChannel(), love.thread.newChannel(), love.thread.newChannel()
    first_table = true
    if AI.headless then
        AI.allow_joker_upgrades = os.getenv("BALATRO_AI_JOKER_UPGRADES") == "1"
        AI.active = true
        return requests, responses
    end
    worker = love.thread.newThread("engine/ai_bridge.lua")
    serial = serial + 1
    local session = string.format("%d-%.0f-%d", os.time(), love.timer.getTime()*1000000, serial)
    local integrated = false
    AI.allow_joker_upgrades = false
    if love.system.getOS() == "Windows" and love.filesystem.getInfo("balatro-model.dat") then
        local ok, mode, _, _, _, _, upgrades = pcall(function() return require("engine/model_windows").read() end)
        if not ok then message("AI: open model settings and save again"); return end
        integrated = mode == "api"
        AI.allow_joker_upgrades = upgrades
    end
    if not AI.allow_joker_upgrades and BP.upgrade_mode then
        if BP.preview_card and G.OVERLAY_MENU then G.FUNCS.bp_close_preview() end
        BP.exit_upgrade_mode()
    end
    worker:start(session, requests, responses, stopping)
    G.CONTROLLER:cancel_player_input()
    G.CONTROLLER:set_HID_flags("mouse")
    love.mouse.setVisible(true)
    AI.active = true
    notice = nil
    if integrated then
        model_session, status_timer = session, 0
        if not publish_log_run() then AI.stop(); message("AI: cannot write to the game save directory"); return end
        local ok, started = pcall(function() return require("engine/model_windows").launch(session) end)
        if not ok or not started then AI.stop(); message("AI: could not start balatro_mcp.exe") end
    end
end

function AI.thread_error(thread)
    if thread ~= worker then return false end
    AI.stop()
    message("AI / MCP: could not use the balatro-ai save folder")
    return true
end

-- Only physical input goes through the event pump. F8 always belongs to the player.
function AI.owns_event(name, key)
    if not AI.active or name == "mousemoved" then return false end
    if (name == "keypressed" or name == "keyreleased") and key == "f8" then return false end
    return name:match("^mouse") or name:match("^touch") or name:match("^gamepad")
        or name:match("^joystick") or name:match("^key") or name:match("^text") or name == "wheelmoved"
end

local function same_view(view)
    return view.state == G.STATE and view.overlay == G.OVERLAY_MENU and view.run == G.GAME and not G.screenwipe
end

local function finish(status)
    responses:push({status = status})
end

local function available(node)
    if not V.targetable(node) then return false end
    for _, current in ipairs(G.DRAW_HASH) do
        if current == node then return true end
    end
    return false
end

local function hand_plan(req, view)
    local select_only = req.kind == "select"
    local pack = G.STATE == G.STATES.TAROT_PACK or G.STATE == G.STATES.SPECTRAL_PACK or G.STATE == G.STATES.PLANET_PACK
    if (G.STATE ~= G.STATES.SELECTING_HAND and not (select_only and pack)) or G.OVERLAY_MENU
        or not G.hand or (not req.arg:match("^%d[%d,]*$") and not (select_only and req.arg == "-")) then
        finish("unavailable"); return
    end
    if req.kind == "discard" and G.GAME.current_round.discards_left <= 0 then
        finish("no_discards"); return
    end
    local wanted, order, clicks = {}, {}, {}
    for index in req.arg:gmatch("%d+") do
        local card = view.targets["hand" .. index]
        if not available(card) or wanted[card] or card.area ~= G.hand then finish("unavailable"); return end
        wanted[card] = true
        order[#order+1] = card
    end
    if #order > math.min(5, G.hand.config.highlighted_limit) then finish("unavailable"); return end
    for _, card in ipairs(G.hand.highlighted) do
        if not wanted[card] then clicks[#clicks+1] = card end
    end
    for _, card in ipairs(order) do
        if not card.highlighted then clicks[#clicks+1] = card end
    end
    for _, card in ipairs(clicks) do
        if not available(card) then finish("unavailable"); return end
    end
    for i, card in ipairs(clicks) do card:click(i > 1) end
    if #G.hand.highlighted ~= #order then finish("selection_changed"); return end
    for _, card in ipairs(order) do
        if not card.highlighted then finish("selection_changed"); return end
    end
    if select_only then finish("ok"); return end
    local play = req.kind == "play"
    local button = G.buttons and G.buttons:get_UIE_by_ID(play and "play_button" or "discard_button")
    if not available(button) then finish("unavailable"); return end
    G.FUNCS[play and "can_play" or "can_discard"](button)
    if V.action(button) ~= req.kind.."_selected" then finish("unavailable"); return end
    button:click()
    finish("ok")
end

local function enter_text(target, input)
    target:click()
    local hook = G.CONTROLLER.text_input_hook
    if not hook or not target.children[1] or hook ~= target.children[1].children[1] then
        finish("unavailable"); return
    end
    local field = hook.config.ref_table
    if #input > field.max_length then finish("unavailable"); return end
    for i = 1, field.max_length do G.FUNCS.text_input_key({key = "right"}) end
    for i = 1, field.max_length do G.FUNCS.text_input_key({key = "backspace"}) end
    for char in input:gmatch(".") do
        G.FUNCS.text_input_key({key = char == " " and "space" or char})
    end
    G.FUNCS.text_input_key({key = "return"})
    finish("ok")
end

function AI.update(dt)
    if not AI.active then return end
    if model_session then
        status_timer = status_timer - dt
        if status_timer <= 0 then
            status_timer = 0.25
            local path = "balatro-ai/model-status"
            local report = love.filesystem.getInfo(path) and love.filesystem.read(path)
            if report and report:sub(1,#model_session+1) == model_session.." " then
                local result = report:sub(#model_session+2)
                AI.stop(); message(result); notice_until = love.timer.getTime()+12
                return
            end
        end
        if G.STATE == G.STATES.GAME_OVER then AI.stop(); message("AI: Game over"); return end
    end
    if not AI.playable() then AI.stop(); return end
    if AI.at_win() then
        AI.waiting_for_player = true
        love.mouse.setVisible(true)
        local req = requests:pop()
        if capture or (req and req.kind == "state") then
            responses:push({text = AI.result("Won ante 8") .. " | Only the player can continue into Endless."})
        elseif req then
            responses:push({status = "awaiting_player"})
        end
        capture, frame, V.words, V.captions = nil, nil, nil, nil
        return
    end
    if AI.waiting_for_player then AI.stop(); return end
    -- Use the same rendered table in the background whenever LÖVE can draw it.
    if not AI.headless and (not love.graphics.isActive() or love.graphics.getWidth() == 0 or love.graphics.getHeight() == 0) then
        if capture or requests:pop() then
            finish("render_paused")
        end
        capture, frame, V.words, V.captions = nil, nil, nil, nil
        return
    end
    if frame and not same_view(frame) then frame = nil end
    local req = requests:pop()
    if not req then return end
    if os.time() > req.expires then finish("expired"); return end
    if req.kind == "state" then
        req.first_sample = AI.headless and G.TIMERS.REAL or love.timer.getTime()
        capture = req
    elseif not frame or req.frame ~= frame.id then
        finish("view_changed")
    elseif req.arg then
        local view = frame
        frame = nil
        if G.CONTROLLER.locks.frame or (G.CONTROLLER.locked and not G.SETTINGS.paused) then finish("busy"); return end
        if not view.targets then finish("view_changed"); return end
        if req.kind == "play" or req.kind == "discard" or req.kind == "select" then
            hand_plan(req, view)
        elseif req.kind == "adjust" or req.kind == "write" then
            local key, value = req.arg:match("^([%w_]+),(.*)$")
            local target = view.targets[key]
            if not available(target) then finish("unavailable"); return end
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
                enter_text(target, input)
            end
        elseif req.kind == "reorder" then
            local src, dst = req.arg:match("^(%w+),(%w+)$")
            local a, b = view.targets[src], view.targets[dst]
            if not a or not b or a == b or not a.area or a.area ~= b.area
                or (a.area ~= G.hand and a.area ~= G.jokers and a.area ~= G.consumeables) then
                finish("unavailable"); return
            end
            if not available(a) or not available(b) or not a.states.drag.can or a.pinned or b.pinned then
                finish("unavailable"); return
            end
            local area, from, to = a.area
            for i, card in ipairs(area.cards) do
                if card == a then from = i elseif card == b then to = i end
            end
            if not from or not to then finish("view_changed"); return end
            table.insert(area.cards, to, table.remove(area.cards, from))
            area:set_ranks()
            area:align_cards()
            finish("ok")
        else
            local target = view.targets[req.arg]
            if not available(target) or view.actions[req.arg] ~= V.action(target) then finish("unavailable"); return end
            target:click()
            finish("ok")
        end
    else
        finish("unavailable")
    end
end

function AI.before_draw()
    if AI.headless then
        if capture and V.settled() then V.words, V.captions = {}, {} end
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
    local text = AI.active and (AI.at_win() and "AI finished / F8: take control to choose Endless" or
        (model_session and "Model API    F8: Stop" or "AI / MCP    F8: Stop")) or notice
    lg.setColor(0.08, 0.09, 0.10, 0.9)
    lg.rectangle("fill", 4, 4, lg.getFont():getWidth(text) + 14, lg.getFont():getHeight() + 6, 4)
    lg.setColor(1, 1, 1, 1)
    lg.print(text, 11, 7)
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
        frame = {id = req.id, state = G.STATE, overlay = G.OVERLAY_MENU, run = G.GAME, first_table = first_table}
        local text = V.snapshot(frame)
        V.words, V.captions = nil, nil
        local layout = text:match("^(.-)Table text:")
        if not V.ready(frame.targets, req.first_sample) or req.layout ~= layout then
            req.sample_at = love.timer.getTime() + (AI.headless and 0 or 0.18)
            req.layout, capture, frame = layout, req, nil
            return
        end
        first_table = false
        responses:push({text = text})
    end
end

return AI
