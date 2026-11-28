-- Build an accessibility view from this frame's painted text and mouse targets.
-- No deck/discard lists, score evaluator, RNG, or general game-object serialization.
local V = {}
local actions = {
    select_blind="select_blind", skip_blind="skip_blind", toggle_shop="next_round",
    reroll_shop="reroll", cash_out="cash_out", skip_booster="skip_pack",
    buy_from_shop="buy", redeem_from_shop="redeem", open_booster="open_pack",
    sell_card="sell", use_card="use", bp_toggle_upgrade="upgrade_mode",
    bp_upgrade_card="upgrade", bp_confirm_upgrade="confirm_upgrade", bp_close_preview="back",
    bp_invisible_pick="copy", exit_overlay_menu="back", run_info="run_info", deck_info="deck_info", change_tab="tab",
    play_cards_from_highlighted="play_selected", discard_cards_from_highlighted="discard_selected",
}
local button_labels = {can_open="open_pack", can_redeem="redeem", can_select_card="take", can_buy_and_use="buy_and_use"}

local function on_current_overlay(node)
    local box = node.UIBox or (node.area and node.area.parent and node.area.parent.UIBox)
    while box do
        if box == G.OVERLAY_MENU then return true end
        box = box.parent and box.parent.UIBox
    end
    return false
end

local function text_localize(args, category)
    return localize(args, category, true)
end

-- Flatten only the public tooltip's text nodes. Do not walk card objects,
-- callback tables or alternative strings from animated effects.
local function append_text(out, nodes)
    if type(nodes) == "string" then out[#out+1] = nodes; return end
    if type(nodes) ~= "table" then return end
    if nodes.config and type(nodes.config.text) == "string" then
        out[#out+1] = nodes.config.text
    else
        for _, child in ipairs(nodes.nodes or nodes) do append_text(out, child) end
    end
end

local function tooltip_text(ui)
    local out = {}
    append_text(out, ui.name)
    append_text(out, ui.main)
    for _, info in ipairs(ui.info or {}) do
        append_text(out, info.name)
        append_text(out, info)
    end
    for _, badge in ipairs(ui.badges or {}) do
        out[#out+1] = localize(badge, "labels")
    end
    return (table.concat(out, " "):gsub("%s+", " "))
end

local function screen_point(node, t, u, v)
    local container = node.container
    local x, y = t.x + t.w*u, t.y + t.h*v
    if container and container ~= node then
        local c = container.T
        local dx, dy = x - c.w/2, y - c.h/2
        local cos, sin = math.cos(c.r), math.sin(c.r)
        x, y = c.x + c.w/2 + cos*dx - sin*dy, c.y + c.h/2 + sin*dx + cos*dy
    end
    local scale = G.TILESIZE*G.TILESCALE
    return x*scale, y*scale
end

-- Called only while a state response is being rendered. Use the displayed
-- string, including the currently painted DynaText letters, never a ref_table.
function V.record(node)
    if node.config.ai_private or (BP and BP.PREVIEW and BP.PREVIEW.ui and node.UIBox == BP.PREVIEW.ui) then return end
    if G.OVERLAY_MENU and not on_current_overlay(node) then return end
    local x, y = screen_point(node, node.VT, 0.5, 0.5)
    if x < 0 or y < 0 or x >= love.graphics.getWidth() or y >= love.graphics.getHeight() then return end
    local tip = node.config.tooltip or node.config.on_demand_tooltip
    if tip and tip.text then
        local out = {}
        append_text(out, tip.title)
        if type(tip.text) == "table" then
            for _, part in ipairs(tip.text) do
                if type(part) == "table" and part.ref_table and part.ref_value then
                    out[#out+1] = tostring(part.ref_table[part.ref_value])
                else
                    append_text(out, part)
                end
            end
        else
            append_text(out, tip.text)
        end
        V.words[#V.words+1] = table.concat(out, " ")
    end
    if node.config.detailed_tooltip then
        V.words[#V.words+1] = tooltip_text(generate_card_ui(node.config.detailed_tooltip, nil, nil, nil, nil, nil, nil, nil, text_localize))
    end
    local text
    if node.UIT == G.UIT.T and node.config.scale then
        text = node.config.text
    elseif node.UIT == G.UIT.O then
        local obj = node.config.object
        if obj and obj.config and obj.config.tag and obj.config.tag.get_uibox_table then
            local tag = obj.config.tag
            text = tag.hide_ability and "Unknown tag" or tooltip_text(tag:get_uibox_table({}, text_localize).ability_UIBox_table)
        elseif obj and obj:is(DynaText) then
            local letters = {}
            for i, letter in ipairs(obj.strings[obj.focused_string].letters) do
                local colour = letter.prefix or letter.suffix or letter.colour or obj.colours[i % #obj.colours + 1]
                if colour[4] > 0.1 and (obj.config.min_cycle_time == 0 or letter.pop_in > 0.5) then
                    letters[#letters+1] = letter.char
                end
            end
            text = table.concat(letters)
        end
    end
    if type(text) == "string" and text:find("%S") then
        V.words[#V.words+1] = text:gsub("%s+", " ")
        local parent = node
        while parent and parent.UIT do
            if parent.config.button then
                V.captions[parent] = V.captions[parent] and (V.captions[parent] .. " " .. text) or text
                break
            end
            parent = parent.parent
        end
    end
end

-- Use the same topmost hoverable hit as the mouse controller. In overlapping
-- hands the exposed strip of a card is often clickable even when its centre isn't.
local points = {{0.5,0.5}, {0.18,0.35}, {0.8,0.35}, {0.08,0.2}, {0.5,0.85}, {0.5,0.1}}
function V.point(node)
    if not node or node.REMOVED or not node.states.visible or not node.states.hover.can then return end
    if node.under_overlay or (G.OVERLAY_MENU and not on_current_overlay(node)) then return end
    local scale = G.TILESIZE*G.TILESCALE
    for _, uv in ipairs(points) do
        local x, y = screen_point(node, node.CT or node.T, uv[1], uv[2])
        if x >= 0 and y >= 0 and x < love.graphics.getWidth() and y < love.graphics.getHeight() then
            local p = {x = x/scale, y = y/scale}
            for i = #G.DRAW_HASH, 1, -1 do
                local hit = G.DRAW_HASH[i]
                if not hit.REMOVED and hit.states.collide.can and hit.states.hover.can
                    and not hit.states.drag.is and hit:collides_with_point(p) then
                    if hit == node or (hit.config and hit.config.button_UIE == node) then return x, y end
                    break
                end
            end
        end
    end
end

function V.action(node)
    local c = node.config
    if not node.UIT or node.disable_button then return end
    if c.func == "slider" then return "slider" end
    if not c.button or c.button == "sl" or c.button == "bp_start_ai" then return end
    return button_labels[c.func] or actions[c.button] or c.button:lower()
end

local function card_label(card)
    -- Crimson Heart / Amber Acorn, the Fish, Wheel and House can hide cards.
    if card.facing ~= "front" or card.sprite_facing ~= "front" or card.VT.w < card.T.w*0.5
        or (card.dissolve or 0) > 0 or card.vortex then return "face down / obscured" end
    local center = card.config.center
    local label
    if card.ability.effect == "Stone Card" then
        label = "Stone Card"
    elseif card.children.front and card.base and card.base.suit then
        label = card.base.value .. " of " .. card.base.suit
        if center.set == "Enhanced" then label = label .. " / " .. center.name end
    elseif center.unlocked == false and not card.bypass_lock then
        label = "locked " .. center.set
    elseif center.discovered or card.bypass_lock then
        label = center.name
    else
        label = "undiscovered " .. center.set
    end
    if card.debuff then label = label .. " (debuffed)" end
    if card.seal then label = label .. " / " .. card.seal .. " seal" end
    if card.edition and card.edition.type then label = label .. " / " .. card.edition.type end
    if card.children.price and card.children.price.states.visible then label = label .. " $" .. card.cost end
    if card.area and (card.area == G.jokers or card.area == G.consumeables) and card.sell_cost_label then
        label = label .. " (sell $" .. card.sell_cost_label .. ")"
    end
    if card.greyed then label = label .. " (greyed)" end
    if card.generate_UIBox_ability_table and not card.no_ui then
        local ui = card:generate_UIBox_ability_table(text_localize)
        label = label .. " — " .. tooltip_text(ui)
        if ui.card_type == "Joker" or ui.badges.force_rarity then
            label = label .. " (" .. localize(({"k_common","k_uncommon","k_rare","k_legendary"})[center.rarity]) .. ")"
        end
        if card.ability.blueprint_compat and card.area == G.jokers then
            label = label .. " " .. localize("k_" .. card.ability.blueprint_compat)
        end
    end
    return label
end

local areas = {{"hand","hand"}, {"jokers","joker"}, {"consumeables","item"},
    {"shop_jokers","shop"}, {"shop_vouchers","voucher"}, {"shop_booster","booster"}, {"pack_cards","pack"}}

function V.snapshot(frame)
    local targets, drawn, lines, controls = {}, {}, {}, {}
    frame.targets = targets
    for _, node in ipairs(G.DRAW_HASH) do drawn[node] = true end
    if not G.OVERLAY_MENU then
        for _, spec in ipairs(areas) do
            local area = G[spec[1]]
            local group = {}
            if area and area.cards and not area.REMOVED then
                for index, card in ipairs(area.cards) do
                    if drawn[card] and V.point(card) then
                        local key = spec[2] .. index
                        targets[key] = card
                        group[#group+1] = key .. "=" .. card_label(card) .. (card.highlighted and " [selected]" or "")
                    end
                end
            end
            if #group > 0 then lines[#lines+1] = table.concat(group, "; ") end
        end
    end
    local page_cards = 0
    for _, node in ipairs(G.DRAW_HASH) do
        local name = V.action(node)
        if G.OVERLAY_MENU and node.generate_UIBox_ability_table and node.area and on_current_overlay(node) and V.point(node) then
            page_cards = page_cards + 1
            local key = "card" .. page_cards
            targets[key] = node
            lines[#lines+1] = key .. "=" .. card_label(node)
        end
        if G.deck and node.area == G.deck and not G.OVERLAY_MENU then name = "view_deck" end
        if name and V.point(node) then
            local key = name
            local i = 1
            while targets[key] and targets[key] ~= node do i = i+1; key = name .. i end
            if not targets[key] then
                targets[key] = node
                local caption = V.captions and V.captions[node]
                if name == "slider" then
                    local s = node.children[1].config.ref_table
                    caption = string.format("%s %s [%s..%s]", s.label or s.ref_value, s.text, s.min, s.max)
                elseif name == "toggle_button" then
                    local t = node.config.ref_table
                    caption = (t.label or t.ref_value) .. (t.ref_table[t.ref_value] and " (on)" or " (off)")
                elseif name == "option_cycle" then
                    local t = node.config.ref_table
                    caption = (t.label or "Option") .. " " .. (caption or node.config.ref_value)
                end
                controls[#controls+1] = caption and (key .. "=" .. caption) or key
            end
        end
    end
    if G.STATE == G.STATES.SELECTING_HAND and not G.OVERLAY_MENU then
        lines[#lines+1] = "Hand commands: play_hand([slots]), discard([slots])."
        if targets.view_deck then lines[#lines+1] = G.UIDEF.deck_preview({text_only = true}) end
    end
    if G.STAGE and G.STAGE == G.STAGES.RUN and not G.OVERLAY_MENU then
        local mods = G.GAME.modifiers
        lines[#lines+1] = "Cash-out: $" .. (mods.no_extra_hand_money and 0 or mods.money_per_hand or 1) .. " per unused hand this run."
    end
    lines[#lines+1] = "Buttons: " .. table.concat(controls, ", ")
    lines[#lines+1] = "Table text: " .. table.concat(V.words, " ")
    return table.concat(lines, "\n")
end

-- The logical phase can change ahead of its UI (dealing, shop entry, cash-out).
-- Wait for the controls the player would actually use in that phase.
function V.ready(targets, first_sample)
    if G.OVERLAY_MENU or G.OVERLAY_TUTORIAL then return true end
    if G.STATE == G.STATES.BLIND_SELECT then return targets.select_blind ~= nil end
    if G.STATE == G.STATES.ROUND_EVAL then return targets.cash_out ~= nil end
    if G.STATE == G.STATES.SHOP then
        if not targets.next_round or not G.shop or not G.shop.bp_stock_ready then return false end
        -- Stock and its price labels slide in separately. A long-lived
        -- obstruction should still return what is currently visible.
        if love.timer.getTime() - first_sample < 2.5 then
            for _, area in ipairs({G.shop_jokers, G.shop_vouchers, G.shop_booster}) do
                for _, card in ipairs(area.cards or {}) do
                    if not card.children.price or (card.dissolve or 0) > 0 then return false end
                end
            end
        end
        return math.abs(G.shop.T.y - G.shop.VT.y) < 0.12
    end
    if G.STATE == G.STATES.TAROT_PACK or G.STATE == G.STATES.PLANET_PACK or G.STATE == G.STATES.BUFFOON_PACK
        or G.STATE == G.STATES.STANDARD_PACK or G.STATE == G.STATES.SPECTRAL_PACK then
        return targets.pack1 ~= nil
    end
    if G.STATE == G.STATES.SELECTING_HAND then
        if not G.hand or not G.hand.cards then return false end
        for i, card in ipairs(G.hand.cards) do
            if not targets["hand" .. i] and (card.facing ~= card.sprite_facing or math.abs(card.VT.x-card.T.x) > 0.15) then return false end
        end
        return #G.hand.cards > 0
    end
    return true
end

return V
