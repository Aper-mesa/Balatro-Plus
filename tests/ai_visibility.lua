-- Run from the repository root with Lua 5.1 or LuaJIT.
local view = require "engine/ai_table"
local function private()
    error("A public table description tried to read hidden data")
end
local secret = setmetatable({}, {__index = private})
love = {graphics = {getWidth = function() return 800 end, getHeight = function() return 600 end}}
G = {
    TILESIZE = 1, TILESCALE = 1, DRAW_HASH = {}, STATES = {SELECTING_HAND = 1}, STATE = 1,
    hand = {cards = {}}, deck = secret, GAME = secret, discard = secret,
    pack_cards = {REMOVED = true}, -- removed areas may still be referenced between phases
}

local function add_card(x)
    local card = {
        T = {x=x, y=50, w=40, h=60}, VT = {w=40}, area = G.hand,
        facing = "front", sprite_facing = "front", children = {front = {}},
        config = {center = {set = "Default"}}, ability = {}, base = {value="Ace", suit="Spades"},
        states = {visible=true, hover={can=true}, collide={can=true}, drag={is=false}},
    }
    function card:collides_with_point(p)
        return p.x >= self.T.x and p.x <= self.T.x+self.T.w and p.y >= 50 and p.y <= 110
    end
    table.insert(G.hand.cards, card)
    table.insert(G.DRAW_HASH, card)
    return card
end

local ace = add_card(20)
function ace:generate_UIBox_ability_table(localizer)
    assert(type(localizer) == "function", "expected read-only tooltip localization")
    return {name="Public card", main={{{config={text="+11 chips"}}}}, info={}, badges={}}
end
local back = add_card(80)
back.sprite_facing, back.base, back.ability = "back", secret, secret
back.generate_UIBox_ability_table = private
local stone = add_card(140)
stone.ability.effect, stone.base = "Stone Card", secret
local covered = add_card(220)
covered.base = secret
add_card(220) -- opaque card above the same hit area
local offscreen = add_card(1000)
offscreen.base = secret
local unknown = add_card(300)
unknown.config.center = {name="unseen identity", set="Joker", discovered=false}
unknown.children = {}
view.words = {"Hands 4"}
local frame = {}
local text = view.snapshot(frame)
assert(text:find("hand1=Ace of Spades", 1, true))
assert(text:find("Public card +11 chips", 1, true))
assert(text:find("hand2=face down / obscured", 1, true))
assert(text:find("hand3=Stone Card", 1, true))
assert(not frame.targets.hand4 and frame.targets.hand5 and not frame.targets.hand6)
assert(text:find("undiscovered Joker", 1, true) and not text:find("unseen identity", 1, true))
G.OVERLAY_MENU = {}
view.snapshot(frame)
assert(not next(frame.targets), "background cards exposed through an overlay")
assert(view.action({UIT=1, config={button="sl"}}) == nil)
assert(view.action({UIT=1, config={button="settings"}}) == "settings")
assert(view.action({UIT=1, config={button="sort_hand_suit"}}) == "sort_hand_suit")
view.words = {}
view.record({config={ai_private=true}, VT=secret})
assert(#view.words == 0, "seed field must never enter the text response")
print("AI visibility checks passed")
