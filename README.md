# Balatro Plus

Balatro Plus 是基于 **Balatro 1.0.1o** 源码的修改版，当前版本号 **1.0.1o-PLUS.4**。

## 功能

- 小丑牌可在商店升级
- 选项新增SL按钮，可一键SL
- 实时分数预览
- AI 代打与实时观战，可用 MCP 接入玩家自己的文本模型

## 用自己的模型代打

1. 准备包含本次 Lua 改动的完整游戏。使用支持 **stdio MCP** 的客户端，在客户端中选择自己的模型并配置凭据。模型通过文本读取当前页面，按名称和槽位提交操作。
2. 在源码目录运行以下命令，安装玩家侧 MCP 适配器的依赖。示例使用 Windows PowerShell 和 Python 3.10 或更高版本。

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install "mcp>=1.12,<2"
   ```

3. 在客户端的 MCP 配置中添加以下服务，把两个路径换成自己的绝对路径。配置完成后重载客户端。游戏与适配器在同一台电脑上运行。

   ```json
   {
     "mcpServers": {
       "balatro": {
         "command": "C:/Games/Balatro-Plus/.venv/Scripts/python.exe",
         "args": ["C:/Games/Balatro-Plus/ai/balatro_mcp.py"]
       }
     }
   }
   ```

4. 在主菜单或牌桌按 **F8**，或在选项中点击 **AI / MCP (F8)**。左上角出现接管标志后，可以告诉模型「用 Balatro 工具接手这局，目标是击败第 8 底注的 Boss」。再次按 **F8** 即可拿回控制权。

连接时，MCP 会向模型提供胜利条件、基本计分规则和操作示例。首次读取牌桌时也会附上简明说明，提醒模型尽量少用出牌次数过关。通常每剩一次出牌可多得 $1，牌组或挑战规则可能改变奖励。选牌、拖牌、出牌和结算都走游戏原有的输入和动画流程，玩家可以跟着窗口内的圆环观看。

| 模型工具 | 用法 |
| --- | --- |
| `get_state()` | 一次读取当前页面的文字、牌及其公开提示（含效果、当前数值、印章等）、标签和可用按钮。手牌按槽位编号，盖牌只显示为未知。 |
| `play_hand([1,4])`、`discard([2,3,5])` | 一次指定完整牌组。游戏逐张选牌、确认所选牌，再按出牌或弃牌按钮，并返回操作后的牌桌。 |
| `choose(target)` | 使用当前牌桌列出的名字操作。例如选择 `select_blind` 进入盲注，选择 `shop1` 查看第一件商品，再选择 `buy` 购买。 |
| `reorder(source,destination)` | 用两个槽位调整同一行内的牌序。 |
| `set_value(target,value)`、`enter_text(target,value)` | 调整当前页面的滑块，或填写文本框。 |
| `rules()` | 查阅牌型和基础分、筹码与倍率、盲注、利息、商店及常用指令。 |

接管期间选项、设置、收藏、结算和无尽模式均可访问。SL 回档按钮在界面和执行入口都禁用。模型侧始终隐藏随机种子、牌库顺序和依赖未来随机结果的分数预览。公平代打时，仅向模型开放本项目的 MCP 工具。存档、终端、桌面控制等客户端工具由玩家自行管理。

适配器仅与 LÖVE 存档目录下的 `balatro-ai` 子目录交换页面文本和具名指令，模型服务及费用由玩家选择的客户端管理。若提示找不到正在接管的游戏，可以在 `args` 末尾追加 `"--bridge-dir"` 和该子目录的绝对路径。退出接管后，游戏会关闭本次会话。

## 仓库说明

仓库包含游戏 Lua 源码和玩家侧 Python MCP 适配器。以下内容不包含在仓库中：

- `resources/`：游戏图片、音频、字体等资源
- `localization/`：本地化文本
- `tools/`：开发/打包工具
- `dist/`：构建产物

因此该仓库本身不能直接运行。要构建完整游戏，请自备合法的 Balatro 1.0.1o 游戏文件（包含上述资源和本地化），把本仓库的源码放入对应的源码目录后重新打包/运行。

## 主要改动

- `balatro_plus.lua`（新增）：升级系统、商店预览、隐形小丑选择界面等
- `balatro_plus_upgrades.lua`（新增）：130 条升级数据
- `balatro_plus_preview.lua`（新增）：实时得分预览（沙盒运行真实计分流程）
- `card.lua`：升级标记、特殊小丑牌钩子、描述变量缓存
- `globals.lua`：版本号 `1.0.1o-PLUS.4`
- `main.lua`：加载 Balatro Plus 模块
- `functions/UI_definitions.lua`：商店升级按钮与紧凑布局、暂停菜单 SL 按钮
- `functions/misc_functions.lua`：升级版捷径的顺子判定、SL 存档清除
- `functions/state_events.lua`：升级版冲向月球的利息计算
- `game.lua`：按阶段检查点存档、SL 回档、商店/回合检查点
- `functions/button_callbacks.lua`：SL 按钮逻辑，移除回合内的重复自动存档

## Release

GitHub Releases 只提供打包好的完整游戏 `BalatroPlus.zip`，不提供其他附件。

## 版权

Balatro 的代码和资源版权归其权利人所有。使用、修改和分发前请确认符合相关许可；本仓库不包含官方资源和本地化文件。
