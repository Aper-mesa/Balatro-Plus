-- Player-only overlay, drawn after the game. Its fields never enter the AI table.
local M = {}
local form, font
local function tr(en, zh)
    return G.SETTINGS.language:match("^zh") and zh or en
end
function M.available()
    return not BALATRO_AI.headless and love.system.getOS() == "Windows"
end
function M.open()
    if not M.available() or BALATRO_AI.active then return end
    local ok, mode, url, model, key, effort, upgrades = pcall(function() return require("engine/model_windows").read() end)
    form = {mode=ok and mode or "external", url=url or "https://api.deepseek.com/anthropic", model=model or "deepseek-flash",
        key=key or "", effort=effort or "high", upgrades=upgrades or false,
        error=not ok and tr("Could not load saved settings", "无法读取已有配置") or nil,
        cursor=love.mouse.isVisible(), text_input=love.keyboard.hasTextInput()}
    love.mouse.setVisible(true)
    love.keyboard.setTextInput(true)
end
local function close()
    love.keyboard.setTextInput(form.text_input)
    love.mouse.setVisible(form.cursor)
    form = nil
end
local function save()
    if form.mode == "api" and (form.model == "" or not form.url:match("^https?://[^%s]+$")) then
        form.error = tr("Enter a base URL and model ID", "请填写接口地址和模型 ID")
        return
    end
    if not pcall(function() require("engine/model_windows").save(form.mode,form.url,form.model,form.key,form.effort,form.upgrades) end) then
        form.error = tr("Could not save settings", "配置保存失败")
        return
    end
    close()
end
local function geometry()
    local w,h = love.graphics.getDimensions()
    local scale = math.min(1.5,w/600,h/480)
    return scale,(w-560*scale)/2,(h-448*scale)/2
end
local fields = {"url","model","key"}
local function edit(value)
    if not form.field then return end
    value = value:gsub("[^ -~]","")
    local current = form.selected and "" or form[form.field]
    form[form.field] = (current..value):sub(1,4096)
    form.selected = false
end
function M.event(name,a,b,c)
    if not form then return false end
    if name == "mousepressed" and c == 1 then
        local s,x,y = geometry()
        x,y=(a-x)/s,(b-y)/s
        if x>=22 and x<=538 then
            if y>=50 and y<=88 then
                form.mode=x<280 and "external" or "api"
                form.field=nil
            elseif y>=297 and y<=334 then
                form.field=nil
                if x>=290 then form.upgrades=not form.upgrades
                elseif x<=270 and form.mode=="api" then
                    local next_effort={low="high",high="max",max="low"}
                    form.effort=next_effort[form.effort]
                end
            elseif y>=393 and y<=432 then
                if x<270 then close() elseif x>=290 then save() end
            elseif form.mode=="api" then
                for i,k in ipairs(fields) do
                    local top=118+(i-1)*65
                    if y>=top and y<=top+36 then form.field,form.selected=k,true end
                end
            end
        end
    elseif name == "textinput" then edit(a)
    elseif name == "keypressed" then
        local ctrl=love.keyboard.isDown("lctrl","rctrl")
        if a=="escape" then close()
        elseif a=="return" or a=="kpenter" then save()
        elseif a=="tab" and form.mode=="api" then
            local next_field={url="model",model="key",key="url"}
            form.field,form.selected=next_field[form.field] or "url",true
        elseif form.field then
            if ctrl and a=="v" then edit(love.system.getClipboardText() or "")
            elseif ctrl and a=="a" then form.selected=true
            elseif a=="backspace" or (form.selected and a=="delete") then
                form[form.field]=form.selected and "" or form[form.field]:sub(1,-2)
                form.selected=false
            end
        end
    end
    return name:match("^mouse") or name:match("^touch") or name:match("^gamepad") or name:match("^joystick")
        or name:match("^key") or name:match("^text") or name=="wheelmoved"
end
function M.draw()
    if not form then return end
    local g=love.graphics
    local s,x,y=geometry()
    font=font or g.newFont("resources/fonts/NotoSansSC-Bold.ttf",17)
    g.push("all")
    g.origin()
    g.setColor(0,0,0,0.78)
    g.rectangle("fill",0,0,g.getDimensions())
    g.translate(x,y)
    g.scale(s)
    g.setFont(font)
    g.setColor(0.12,0.18,0.2,1)
    g.rectangle("fill",0,0,560,448,9,9)
    local function label(text,left,top)
        g.setColor(1,1,1,1)
        g.print(text,left,top)
    end
    local function button(text,left,width,top,active)
        g.setColor(active and 0.10 or 0.25,active and 0.48 or 0.30,active and 0.49 or 0.32,1)
        g.rectangle("fill",left,top,width,37,5,5)
        label(text,left+10,top+6)
    end
    label(tr("F8 model control","F8 模型接管"),22,12)
    button(tr("External MCP","外部 MCP"),22,248,50,form.mode=="external")
    button(tr("Model API","模型 API"),290,248,50,form.mode=="api")
    if form.mode=="api" then
        local titles={tr("API base URL (Anthropic Messages)","API 地址（Anthropic Messages）"),tr("Model ID","模型 ID"),"API Key"}
        for i,k in ipairs(fields) do
            local top=118+(i-1)*65
            label(titles[i],22,top-25)
            local value=k=="key" and string.rep("*",math.min(#form.key,24)) or form[k]
            while font:getWidth(value)>490 do value=value:sub(2) end
            button(value..(form.field==k and "|" or ""),22,516,top,form.field==k)
        end
    else
        label(tr("F8 opens the table to your MCP client.","按 F8 后，外部 MCP 客户端可接管牌桌。"),22,124)
    end
    if form.mode=="api" then
        local levels={low=tr("Low","低"),high=tr("High","高"),max=tr("Max","最高")}
        button(tr("Thinking: ","思考深度：")..levels[form.effort],22,248,297,true)
    end
    button(tr("AI Joker upgrades: ","AI 升级小丑：")..(form.upgrades and tr("On","允许") or tr("Off","禁止")),290,248,297,form.upgrades)
    label(form.error or (form.mode=="api" and tr("Click a field to replace it. Ctrl+V to paste.","点击输入框可替换内容，Ctrl+V 粘贴。") or ""),22,353)
    button(tr("Cancel","取消"),22,248,394,false)
    button(tr("Save","保存"),290,248,394,true)
    g.pop()
end
return M
