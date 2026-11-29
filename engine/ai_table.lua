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
        if badge ~= "bp_upgraded" or BALATRO_AI.allow_joker_upgrades then
            out[#out+1] = localize(badge, "labels")
        end
    end
    return (table.concat(out, " "):gsub("%s+", " "))
end

-- Shop objects stay allocated behind booster packs. Resolve the active page
-- by ownership and game phase, including cards' child controls.
local function published(node)
    if G.OVERLAY_MENU and not on_current_overlay(node) then return false end
    local owner, seen = node, {}
    while owner and not seen[owner] do
        seen[owner] = true
        if owner.REMOVED or owner.under_overlay or (owner.states and owner.states.visible == false)
            or (owner.config and owner.config.ai_private) then return false end
        if owner.config and owner.config.id == "bp_upgrade_shop_button"
            and not BALATRO_AI.allow_joker_upgrades then return false end
        if owner == G.shop or owner == G.shop_jokers or owner == G.shop_vouchers or owner == G.shop_booster then
            if G.STATE ~= G.STATES.SHOP then return false end
        elseif owner == G.buttons and G.STATE ~= G.STATES.SELECTING_HAND then return false
        elseif owner == G.round_eval and G.STATE ~= G.STATES.ROUND_EVAL then return false
        elseif owner == G.blind_select and G.STATE ~= G.STATES.BLIND_SELECT then return false end
        owner = owner.area or owner.parent or owner.UIBox
    end
    return true
end

-- Called only while a state response is being rendered. Use the displayed
-- string, including the currently painted DynaText letters, never a ref_table.
function V.record(node)
    if node.config.ai_private or (BP and BP.PREVIEW and BP.PREVIEW.ui and node.UIBox == BP.PREVIEW.ui) then return end
    if not published(node) then return end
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
        if type(text) == "number" then text = tostring(text) end
    elseif node.UIT == G.UIT.O then
        local obj = node.config.object
        if obj and obj.config and obj.config.tag and obj.config.tag.get_uibox_table then
            local tag = obj.config.tag
            text = tag.hide_ability and "Unknown tag" or tooltip_text(tag:get_uibox_table({}, text_localize).ability_UIBox_table)
        elseif obj and obj:is(DynaText) then
            local letters = {}
            for i, letter in ipairs(obj.strings[obj.focused_string].letters) do
                local colour = letter.prefix or letter.suffix or letter.colour or obj.colours[i % #obj.colours + 1]
                if colour[4] > 0.1 and ((BALATRO_AI and BALATRO_AI.headless) or obj.config.min_cycle_time == 0 or letter.pop_in > 0.5) then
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

function V.targetable(node)
    return node and node.states and node.states.visible and node.states.collide.can
        and not node.disable_button and published(node)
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
    if card.facing ~= "front" or card.sprite_facing ~= "front"
        or (card.dissolve or 0) > 0 or card.vortex then return "face down / obscured" end
    local center = card.config.center
    local chinese = G.LANG and G.LANG.key == "zh_CN"
    local function center_name()
        if chinese then
            if center.set == "Booster" then
                return text_localize({type="name_text", set="Other", key=center.key:gsub("_%d+$", "")})
            end
            return text_localize({type="name_text", set=center.set, key=center.key})
        end
        return center.name
    end
    local label
    if card.ability.effect == "Stone Card" then
        label = chinese and center_name() or "Stone Card"
    elseif card.children.front and card.base and card.base.suit then
        if chinese then
            label = localize(card.base.suit, "suits_plural") .. localize(card.base.value, "ranks")
        else
            label = card.base.value .. " of " .. card.base.suit
        end
        if center.set == "Enhanced" then label = label .. " / " .. center_name() end
    elseif center.unlocked == false and not card.bypass_lock then
        label = "locked " .. center.set
    elseif center.discovered or card.bypass_lock or card.bypass_discovery_center then
        label = center_name()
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
            label = label .. " (rarity: " .. localize(({"k_common","k_uncommon","k_rare","k_legendary"})[center.rarity]) .. ")"
        end
        if card.ability.blueprint_compat and card.area == G.jokers then
            label = label .. " " .. localize("k_" .. card.ability.blueprint_compat)
        end
    end
    return label
end

local areas = {{"hand","hand"}, {"jokers","joker"}, {"consumeables","item"},
    {"shop_jokers","shop"}, {"shop_vouchers","voucher"}, {"shop_booster","booster"}, {"pack_cards","pack"}}

local function pack_hint(targets)
    local hint = "Pack: choose('packN') highlights a card. For effects on selected playing cards, use select_hand([slots]) before or after choosing it."
    for i, card in ipairs(G.pack_cards.cards) do
        local slot = "pack"..i
        if targets[slot] == card and card.highlighted then
            local center = card.config.center
            if card.facing == "front" and card.sprite_facing == "front" and (card.dissolve or 0) == 0 and not card.vortex
                and (center.unlocked ~= false or card.bypass_lock) and (center.discovered or card.bypass_discovery_center) then
                local effect = card.ability.consumeable
                local maximum = effect and (effect.mod_num or effect.max_highlighted)
                if card.ability.name == "Aura" then maximum = 1 end
                if maximum then
                    local minimum = effect.min_highlighted or 1
                    local range = minimum == maximum and tostring(minimum) or minimum.."-"..maximum
                    hint = hint.." "..slot.." needs "..range.." hand target(s); selected: "..#G.hand.highlighted.."."
                end
            end
            for key, target in pairs(targets) do
                if V.action(target) == "use" and target.config.ref_table == card then
                    return hint.." Ready: choose('"..key.."') to use "..slot.."."
                end
            end
            return hint.." Use is unavailable for "..slot.." (target count or effect requirements not met). Available actions: change the selected cards or choose('skip_pack')."
        end
    end
    return hint.." Then choose its enabled use button."
end

function V.snapshot(frame)
    local targets, drawn, lines, controls = {}, {}, {}, {}
    local reorder_rows, sellable, joker_slots = {}, {}, {}
    frame.targets, frame.actions = targets, {}
    if G.STAGE and G.STAGE == G.STAGES.RUN then
        local stake = G.P_CENTER_POOLS.Stake[G.GAME.stake]
        lines[#lines+1] = string.format("Deck: %s | Stake (difficulty %d/8): %s | Ante: %d/%d",
            G.GAME.selected_back.loc_name, G.GAME.stake, text_localize({type="name_text", set="Stake", key=stake.key}),
            G.GAME.round_resets.ante, G.GAME.win_ante)
    end
    for _, node in ipairs(G.DRAW_HASH) do drawn[node] = true end
    if not G.OVERLAY_MENU then
        for _, spec in ipairs(areas) do
            local area = G[spec[1]]
            local group, movable = {}, {}
            if area and area.cards and not area.REMOVED then
                for index, card in ipairs(area.cards) do
                    if drawn[card] and V.targetable(card) then
                        local key = spec[2] .. index
                        targets[key] = card
                        group[#group+1] = key .. "=" .. card_label(card) .. (card.highlighted and " [selected]" or "")
                        if (area == G.hand or area == G.jokers or area == G.consumeables)
                            and card.states.drag.can and not card.pinned then movable[#movable+1] = key end
                        if area == G.jokers then
                            joker_slots[card] = key
                            if not (BP and BP.upgrade_mode) and card:can_sell_card() then sellable[#sellable+1] = key end
                        end
                    end
                end
            end
            if #group > 0 then lines[#lines+1] = table.concat(group, "; ") end
            if #movable > 1 then reorder_rows[#reorder_rows+1] = table.concat(movable, ",") end
        end
    end
    if G.jokers and G.jokers.config and not G.OVERLAY_MENU then
        local used = #G.jokers.cards
        local limit = G.jokers.config.card_limit or 0
        local free = math.max(0, limit - used)
        lines[#lines+1] = string.format("Jokers: %d/%d (%s)", used, limit,
            free > 0 and (free.." free") or "full, 0 free")
    end
    local page_cards = 0
    for _, node in ipairs(G.DRAW_HASH) do
        local name = V.action(node)
        if G.OVERLAY_MENU and node.generate_UIBox_ability_table and node.area and on_current_overlay(node) and V.targetable(node) then
            page_cards = page_cards + 1
            local key = "card" .. page_cards
            targets[key] = node
            lines[#lines+1] = key .. "=" .. card_label(node)
        end
        if G.deck and node.area == G.deck and G.deck.cards[1] == node and not G.OVERLAY_MENU then name = "view_deck" end
        if name and V.targetable(node) then
            local key = name
            local i = 1
            while targets[key] and targets[key] ~= node do i = i+1; key = name .. i end
            if not targets[key] then
                targets[key] = node
                frame.actions[key] = V.action(node)
                local caption = V.captions and V.captions[node]
                if name == "run_info" then
                    caption = "current hand levels, Chips x Mult, times played, blinds and vouchers"
                elseif name == "view_deck" then
                    caption = G.STATE == G.STATES.SELECTING_HAND and "remaining cards or full deck; deck effect"
                        or "full deck and deck effect"
                elseif name == "sort_hand_value" then caption = "sort hand by rank"
                elseif name == "sort_hand_suit" then caption = "sort hand by suit"
                elseif name == "sell" and joker_slots[node.config.ref_table] then
                    caption = (caption or "Sell").." ("..joker_slots[node.config.ref_table]..")"
                elseif name == "slider" then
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
    if #reorder_rows > 0 then
        lines[#lines+1] = "reorder(source,destination) within a row: "..table.concat(reorder_rows, " | ")
    end
    if #sellable > 0 then
        lines[#lines+1] = "Jokers with a sell button: "..table.concat(sellable, ",")..". Choose the Joker, then its sell button to sell."
    end
    if not G.OVERLAY_MENU and targets.pack1 and (G.STATE == G.STATES.TAROT_PACK or G.STATE == G.STATES.SPECTRAL_PACK) then
        lines[#lines+1] = pack_hint(targets)
    end
    if not G.OVERLAY_MENU and targets.pack1 and G.pack_cards then
        local joker_pack = false
        for _, card in ipairs(G.pack_cards.cards) do
            if card.ability and card.ability.set == "Joker" then joker_pack = true; break end
        end
        if joker_pack and G.jokers and G.jokers.config
            and #G.jokers.cards >= G.jokers.config.card_limit then
            lines[#lines+1] = "This is a Joker pack. The Joker slots are full ("..
                #G.jokers.cards.."/"..G.jokers.config.card_limit..
                "); take is unavailable while no Joker slot is free."
        end
    end
    if G.STATE == G.STATES.SELECTING_HAND and not G.OVERLAY_MENU then
        local can_discard = G.GAME.current_round.discards_left > 0
        lines[#lines+1] = can_discard and "Hand commands: play_hand([slots]), discard([slots])."
            or "Hand command: play_hand([slots]). No discards left this round."
        if targets.view_deck then lines[#lines+1] = G.UIDEF.deck_preview({text_only = true}) end
    end
    if G.STAGE and G.STAGE == G.STAGES.RUN and not G.OVERLAY_MENU then
        local mods = G.GAME.modifiers
        lines[#lines+1] = "Cash-out: $" .. (mods.no_extra_hand_money and 0 or mods.money_per_hand or 1) .. " per unused hand this run."
    end
    lines[#lines+1] = "Buttons: " .. table.concat(controls, ", ")
    if targets.upgrade_mode or (frame.first_table and BALATRO_AI.allow_joker_upgrades) then
        lines[#lines+1] = "Each owned Joker may be upgraded once in a shop. When upgrade_mode is available, choose it and a Joker to preview its effect and price. Choose confirm_upgrade to pay or back to decline."
    end
    lines[#lines+1] = "Table text: " .. table.concat(V.words, " ")
    return table.concat(lines, "\n")
end

-- The logical phase can change ahead of its UI (dealing, shop entry, cash-out).
-- Wait for the controls the player would actually use in that phase.
function V.settled()
    if not G.SETTINGS.paused then
        for _, event in ipairs(G.E_MANAGER.queues.base) do
            if event.blocking and not event.no_delete then return false end
        end
        if G.hand then
            for _, card in ipairs(G.hand.cards) do
                if card.facing ~= card.sprite_facing then return false end
            end
        end
    end
    return true
end

function V.ready(targets, first_sample)
    if G.OVERLAY_MENU or G.OVERLAY_TUTORIAL then return true end
    if G.STATE == G.STATES.BLIND_SELECT then return targets.select_blind ~= nil end
    if G.STATE == G.STATES.ROUND_EVAL then return targets.cash_out ~= nil end
    if G.STATE == G.STATES.SHOP then
        if not targets.next_round or not G.shop or not G.shop.bp_stock_ready then return false end
        -- Stock and its price labels slide in separately. A long-lived
        -- obstruction should still return what is currently visible.
        local now = BALATRO_AI and BALATRO_AI.headless and G.TIMERS.REAL or love.timer.getTime()
        if now - first_sample < 2.5 then
            for _, area in ipairs({G.shop_jokers, G.shop_vouchers, G.shop_booster}) do
                for _, card in ipairs(area.cards or {}) do
                    if not card.children.price or (card.dissolve or 0) > 0 then return false end
                end
            end
        end
        return true
    end
    if G.STATE == G.STATES.TAROT_PACK or G.STATE == G.STATES.PLANET_PACK or G.STATE == G.STATES.BUFFOON_PACK
        or G.STATE == G.STATES.STANDARD_PACK or G.STATE == G.STATES.SPECTRAL_PACK then
        if not targets.pack1 then return false end
        for _, card in ipairs(G.pack_cards.cards) do
            if (card.dissolve or 0) > 0 or card.facing ~= card.sprite_facing then return false end
        end
        if G.STATE == G.STATES.TAROT_PACK or G.STATE == G.STATES.SPECTRAL_PACK then
            if not targets.skip_pack and not V.settled() then return false end
            for i, card in ipairs(G.hand.cards) do
                if not targets["hand"..i] or card.facing ~= card.sprite_facing then return false end
            end
        end
        return true
    end
    if G.STATE == G.STATES.SELECTING_HAND then
        if G.GAME.blind and G.GAME.blind.block_play then return false end
        if not G.hand or not G.hand.cards then return false end
        for i, card in ipairs(G.hand.cards) do
            if not targets["hand" .. i] or card.facing ~= card.sprite_facing then return false end
        end
        return #G.hand.cards > 0
    end
    return true
end

return V
