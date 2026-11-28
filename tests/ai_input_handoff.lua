-- Run with Lua 5.1 from the repository root.
require "engine/object"
require "engine/controller"
G = {STATE=1, STATES={SPLASH=1}}
local c = Controller()
c:queue_L_cursor_press(2, 2)
assert(c.pressed_keys.escape and not c.held_keys.escape, "Splash click latched Escape")

c:key_press("lctrl")
c:button_press("a")
c.is_cursor_down = true
local dragged = {states={drag={is=true}}, stop_drag=function(self) self.stopped=true end}
c.dragging.target = dragged
c.cursor_down.target, c.cursor_down.handled = dragged, false
c.button_registry.a = {{click=true}}
c:cancel_player_input()
assert(not next(c.held_keys) and not next(c.held_buttons))
assert(not next(c.pressed_keys) and not next(c.pressed_buttons))
assert(not c.is_cursor_down and not c.L_cursor_queue and c.cursor_down.handled)
assert(dragged.stopped and not dragged.states.drag.is and not c.dragging.target)
assert(not c.button_registry.a[1].click)
c:key_press("lctrl")
assert(c.held_keys.lctrl, "Key presses must work again after the handoff")
print("AI input handoff checks passed")
