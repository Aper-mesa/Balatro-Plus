-- Windows integration used only by the player-facing model settings screen.
local ffi = require "ffi"
ffi.cdef[[
typedef struct { unsigned long size; unsigned char *bytes; } BPBlob;
int __stdcall CryptProtectData(const BPBlob *, const unsigned short *, const BPBlob *, void *, void *, unsigned long, BPBlob *);
int __stdcall CryptUnprotectData(const BPBlob *, unsigned short **, const BPBlob *, void *, void *, unsigned long, BPBlob *);
void * __stdcall LocalFree(void *);
int __stdcall MultiByteToWideChar(unsigned int, unsigned long, const char *, int, unsigned short *, int);
void * __stdcall ShellExecuteW(void *, const unsigned short *, const unsigned short *, const unsigned short *, const unsigned short *, int);
int __stdcall MoveFileExW(const unsigned short *, const unsigned short *, unsigned long);
unsigned long __stdcall GetCurrentProcessId(void);
]]
local crypt = ffi.load("crypt32")
local kernel = ffi.load("kernel32")
local shell = ffi.load("shell32")
local M = {}
local function wide(s)
    local buf = ffi.new("unsigned short[?]", #s+1)
    assert(kernel.MultiByteToWideChar(65001, 0, s, #s, buf, #s) > 0)
    return buf
end
local function transform(data, encrypt)
    local blob = ffi.new("BPBlob", #data, ffi.cast("unsigned char *", data))
    local out = ffi.new("BPBlob[1]")
    local fn = encrypt and crypt.CryptProtectData or crypt.CryptUnprotectData
    assert(fn(blob, nil, nil, nil, nil, 1, out) ~= 0, "Windows credential protection failed")
    local result = ffi.string(out[0].bytes, out[0].size)
    kernel.LocalFree(out[0].bytes)
    return result
end
local cfg = "balatro-model.dat"
local deepseek_base = "https://api.deepseek.com"
function M.read()
    if not love.filesystem.getInfo(cfg) then return "external", deepseek_base.."/anthropic", "deepseek-flash", "", "high", false end
    local data = transform(assert(love.filesystem.read(cfg)), false)
    local mode, url, model, key, options = data:match("^([^\n]+)\n([^\n]*)\n([^\n]*)\n([^\n]*)(.*)$")
    assert(mode == "api" or mode == "external")
    local effort, upgrades = "high", "0"
    if options ~= "" then
        effort, upgrades = options:match("^\n(%a+)\n([01])$")
        assert(effort == "low" or effort == "high" or effort == "max")
    end
    local base = url:gsub("/+$", "")
    if base == deepseek_base or base == deepseek_base.."/v1" or base == deepseek_base.."/chat/completions"
        or base == deepseek_base.."/v1/chat/completions" then url = deepseek_base.."/anthropic" end
    return mode, url, model, key, effort, upgrades == "1"
end
function M.save(mode, url, model, key, effort, upgrades)
    local data = transform(table.concat({mode,url,model,key,effort or "high",upgrades and "1" or "0"}, "\n"), true)
    assert(love.filesystem.write(cfg..".tmp", data))
    local dest = love.filesystem.getSaveDirectory().."/"..cfg
    assert(kernel.MoveFileExW(wide(dest..".tmp"), wide(dest), 9) ~= 0)
end
function M.launch(session)
    local dir = love.filesystem.getSourceBaseDirectory()
    local bridge = love.filesystem.getSaveDirectory().."/balatro-ai"
    local args = '--bridge-dir "'..bridge..'" --model-session '..session..' --parent-pid '..tonumber(kernel.GetCurrentProcessId())
    local handle = shell.ShellExecuteW(nil,nil,wide(dir.."/balatro_mcp.exe"),wide(args),wide(dir),0)
    return tonumber(ffi.cast("intptr_t",handle)) > 32
end
return M
