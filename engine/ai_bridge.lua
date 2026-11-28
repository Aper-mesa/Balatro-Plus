-- Only this worker touches the mailbox. No game objects live here.
require "love.filesystem"
require "love.timer"

local session, requests, responses, stopping = ...
local fs = love.filesystem
local dir = "balatro-ai/"
local last_id

local function valid_id(value)
    return value and #value == 32 and value:match("^%x+$")
end

-- The wire format is fixed-size plain text. Never evaluate client input.
local function parse(line)
    if not line or #line > 180 then return end
    local tag, id, expires, command = line:match("^(%S+) (%x+) (%d+) ([^\r\n]+)\n$")
    expires = tonumber(expires)
    if tag ~= session or not valid_id(id) or id == last_id or not expires then return end
    if expires < os.time() or expires > os.time() + (command == "state" and 50 or 30) then return end
    local req = {id = id, expires = expires}
    if command == "state" then req.kind = command; return req end
    local tag_frame, op, arg = command:match("^(%x+) (%a+) ([%w_,%-]+)$")
    if valid_id(tag_frame) and (op == "choose" or op == "adjust" or op == "write" or op == "play" or op == "discard" or op == "reorder" or op == "select") then
        req.kind, req.frame, req.arg = op, tag_frame, arg
        return req
    end
end

assert(fs.createDirectory("balatro-ai"))
-- Reclaim a screenshot left by an interrupted game.
for _, name in ipairs(fs.getDirectoryItems("balatro-ai")) do
    if valid_id(name:match("^(%x+)%.png$")) then fs.remove(dir .. name) end
end
fs.remove(dir .. "request")
fs.remove(dir .. "reply")
assert(fs.write(dir .. "session", session .. "\n"))

local pending
while not stopping:peek() do
    if pending then
        local result = responses:pop()
        if result then
            local status = result.status
            if result.text then status = "state " .. #result.text .. "\n" .. result.text end
            if not stopping:peek() then
                assert(fs.write(dir .. "reply", session .. " " .. pending.id .. " " .. status .. "\n"))
            end
            pending = nil
        end
    elseif fs.getInfo(dir .. "request", "file") then
        local req = parse(fs.read(dir .. "request", 181))
        if req then
            last_id, pending = req.id, req
            requests:push(req)
        end
    end
    love.timer.sleep(0.04)
end

fs.remove(dir .. "session")
fs.remove(dir .. "reply")
fs.remove(dir .. "request")

