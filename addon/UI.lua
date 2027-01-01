-- UI.lua: Compact movable step-list frame and WoW: Forever event driver.
local _, ns = ...

if not CreateFrame then return end

local FRAME_WIDTH = 300
local MAX_ROWS = 36

local frame = CreateFrame("Frame", "ForeverGuideFrame", UIParent, "BackdropTemplate")
frame:SetSize(FRAME_WIDTH, 240)
frame:SetPoint("RIGHT", UIParent, "RIGHT", -32, 60)
frame:SetMovable(true)
frame:EnableMouse(true)
frame:RegisterForDrag("LeftButton")
frame:SetScript("OnDragStart", frame.StartMoving)
frame:SetScript("OnDragStop", frame.StopMovingOrSizing)
frame:SetBackdrop({
  bgFile = "Interface\\Tooltips\\UI-Tooltip-Background",
  edgeFile = "Interface\\Tooltips\\UI-Tooltip-Border",
  tile = true, tileSize = 16, edgeSize = 12,
  insets = { left = 3, right = 3, top = 3, bottom = 3 },
})
frame:SetBackdropColor(0.06, 0.07, 0.09, 0.88)
frame:SetBackdropBorderColor(0.35, 0.38, 0.45, 0.9)

local header = frame:CreateFontString(nil, "OVERLAY", "GameFontNormal")
header:SetPoint("TOPLEFT", frame, "TOPLEFT", 10, -8)
header:SetPoint("RIGHT", frame, "RIGHT", -80, 0)
header:SetJustifyH("LEFT")
header:SetWordWrap(false)

local skipBtn = CreateFrame("Button", nil, frame, "UIPanelButtonTemplate")
skipBtn:SetSize(38, 18)
skipBtn:SetPoint("TOPRIGHT", frame, "TOPRIGHT", -6, -6)
skipBtn:SetText("Skip")
skipBtn:SetScript("OnClick", function()
  local g = ns.GetActiveGuide()
  if not g then return end
  local vis = ns.GetVisibleSteps(g, 1)
  if vis[1] then ns.SkipStep(g.id, vis[1]) end
end)

local debugBtn = CreateFrame("Button", nil, frame, "UIPanelButtonTemplate")
debugBtn:SetSize(30, 18)
debugBtn:SetPoint("RIGHT", skipBtn, "LEFT", -3, 0)
debugBtn:SetText("Dbg")
debugBtn:SetScript("OnClick", function()
  if ns.ShowDebugDialog then ns.ShowDebugDialog() end
end)
debugBtn:SetScript("OnEnter", function(self)
  if GameTooltip then
    GameTooltip:SetOwner(self, "ANCHOR_TOP")
    GameTooltip:SetText("ForeverGuide Debug Report", 1, 0.82, 0)
    GameTooltip:AddLine("Open a copyable diagnostic dump (/fg debug)", 1, 1, 1, true)
    GameTooltip:Show()
  end
end)
debugBtn:SetScript("OnLeave", function()
  if GameTooltip then GameTooltip:Hide() end
end)

local rows = {}
for i = 1, MAX_ROWS do
  local btn = CreateFrame("Button", nil, frame)
  btn:SetSize(FRAME_WIDTH - 16, 16)
  btn:SetPoint("TOPLEFT", frame, "TOPLEFT", 8, -28 - (i - 1) * 16)
  btn:RegisterForClicks("LeftButtonUp")

  local fs = btn:CreateFontString(nil, "OVERLAY", "GameFontHighlightSmall")
  fs:SetPoint("TOPLEFT", btn, "TOPLEFT", 0, 0)
  fs:SetPoint("TOPRIGHT", btn, "TOPRIGHT", 0, 0)
  fs:SetJustifyH("LEFT")
  fs:SetWordWrap(true)
  btn.text = fs
  btn:Hide()
  rows[i] = btn
end

ns.mainFrame = frame

function ns.RefreshUI()
  local guide = ns.GetActiveGuide()
  if not guide then
    header:SetText("ForeverGuide — No guide loaded")
    ns.SetArrowTarget(nil)
    for i = 1, MAX_ROWS do rows[i]:Hide() end
    return
  end

  local db = ns.InitDB()
  local visible = ns.GetVisibleSteps(guide, 1 + (db.visibleUpcoming or 3))
  header:SetText(guide.title)

  if #visible == 0 then
    if ns.TelemetrySyncActiveStep then
      ns.TelemetrySyncActiveStep(guide, nil, nil)
    end
    if ns.ConsumeStepTransitionNote then
      local transNote = ns.ConsumeStepTransitionNote(guide, nil)
      if transNote then
        print("|cff66ccffForeverGuide:|r " .. transNote)
      end
    end
    if guide.nextGuide and ns.guides[guide.nextGuide] then
      ns.SetActiveGuide(guide.nextGuide)
      return
    end
    rows[1].text:SetText("|cff44ff66Guide complete!|r (/fg list)")
    rows[1]:SetScript("OnClick", nil)
    rows[1]:Show()
    for i = 2, MAX_ROWS do rows[i]:Hide() end
    frame:SetHeight(56)
    ns.SetArrowTarget(nil)
    return
  end

  local rowIdx = 0
  local yOffset = 28
  local function pushRow(text, onClick)
    if rowIdx >= MAX_ROWS then return end
    rowIdx = rowIdx + 1
    local r = rows[rowIdx]
    r:ClearAllPoints()
    r:SetPoint("TOPLEFT", frame, "TOPLEFT", 8, -yOffset)
    r.text:SetText(text)
    local h = math.max(16, math.ceil((r.text:GetStringHeight() or 14) + 2))
    r:SetHeight(h)
    r:SetScript("OnClick", onClick)
    r:Show()
    yOffset = yOffset + h
  end

  -- Active step (expanded with NPC subheaders and clickable tasks)
  local active = visible[1]
  local arrowTarget = ns.ResolveArrowTarget(guide, active)
  if ns.TelemetrySyncActiveStep then
    ns.TelemetrySyncActiveStep(guide, active, arrowTarget)
  end
  if ns.ConsumeStepTransitionNote then
    local transNote = ns.ConsumeStepTransitionNote(guide, active)
    if transNote then
      print("|cff66ccffForeverGuide:|r " .. transNote)
    end
  end
  local focusedTask = arrowTarget and arrowTarget.task
  pushRow("|cffffd100" .. ns.FormatStepTitle(active, guide.id) .. "|r", nil)
  local groups = ns.GroupStepTasks(guide.id, active)
  for gi = 1, #groups do
    local grp = groups[gi]
    local indent = ""
    if grp.npcName then
      local npcColor = grp.allDone and "|cff557755" or "|cff99ddff"
      pushRow(npcColor .. grp.npcName .. "|r", nil)
      indent = "  "
    end
    for ii = 1, #grp.items do
      local item = grp.items[ii]
      local task = item.task
      local isFocused = (not item.done and not item.blocked and focusedTask and task == focusedTask)
      local prefix = item.done and "|cff557755[x]|r "
        or (item.blocked and "|cff888888[!]|r "
        or (isFocused and "|cffffd100> [ ]|r " or "|cffffffff[ ]|r "))
      local statusColor = (item.status == "In bags - use item") and "|cff44ff66" or "|cffaaaaaa"
      local suffix = item.status and (" " .. statusColor .. "(" .. item.status .. ")|r") or ""
      local optTag = task.optional and " |cff77aaff(opt)|r" or ""
      local color = item.done and "|cff668866"
        or (item.blocked and "|cff888888"
        or (isFocused and "|cffffffff" or "|cffeeeeee"))
      local capturedIdx = item.taskIdx
      pushRow(indent .. prefix .. color .. task.label .. "|r" .. suffix .. optTag, function()
        ns.ToggleManualTask(guide.id, active.id, capturedIdx)
      end)
      if item.sublines then
        for si2 = 1, #item.sublines do
          local sub = item.sublines[si2]
          local subPrefix = sub.done and "|cff557755[x]|r " or "|cffaaaaaa-|r "
          local subColor = sub.done and "|cff668866" or (item.blocked and "|cff777777" or "|cffcccccc")
          pushRow(indent .. "  " .. subPrefix .. subColor .. sub.text .. "|r", nil)
        end
      end
    end
  end

  if active.note and active.note ~= "" then
    pushRow("|cff99ccffNote:|r |cffcccccc" .. active.note .. "|r", nil)
  end

  -- Upcoming preview steps
  for si = 2, #visible do
    local st = visible[si]
    pushRow("|cff777777Next: " .. ns.FormatStepTitle(st, guide.id) .. "|r", nil)
  end

  for i = rowIdx + 1, MAX_ROWS do
    rows[i]:Hide()
  end
  frame:SetHeight(math.max(64, yOffset + 8))
  ns.SetArrowTarget(arrowTarget)
end

local events = CreateFrame("Frame")
local watchEvents = {
  "PLAYER_ENTERING_WORLD",
  "QUEST_ACCEPTED",
  "QUEST_TURNED_IN",
  "QUEST_LOG_UPDATE",
  "UNIT_QUEST_LOG_CHANGED",
  "BAG_UPDATE_DELAYED",
  "PLAYER_XP_UPDATE",
  "PLAYER_LEVEL_UP",
  "TRAINER_CLOSED",
  "SKILL_LINES_CHANGED",
  "HEARTHSTONE_BOUND",
  "ZONE_CHANGED_NEW_AREA",
  "ZONE_CHANGED",
  "LOOT_OPENED",
}
for i = 1, #watchEvents do
  events:RegisterEvent(watchEvents[i])
end

local seenCorpseGuids = {}
local function extractCreatureNpcId(guid)
  if type(guid) ~= "string" then return nil end
  if issecretvalue and issecretvalue(guid) then return nil end
  local idStr = guid:match("^Creature%-%d+%-%d+%-%d+%-%d+%-(%d+)%-")
  return idStr and tonumber(idStr) or nil
end

local function recordLootedCorpses()
  if not ns.RecordMobKill and not ns.TelemetryOnMobLooted then return false end
  local changed = false
  local foundAny = false
  local lootedItems = {}

  if GetNumLootItems and GetLootSlotLink then
    local n = GetNumLootItems() or 0
    for slot = 1, n do
      local link = GetLootSlotLink(slot)
      if type(link) == "string" then
        local itemId = tonumber(link:match("item:(%d+)"))
        if itemId then
          lootedItems[#lootedItems + 1] = itemId
        end
      end
    end
  end

  if GetNumLootItems and GetLootSourceInfo then
    local n = GetNumLootItems() or 0
    for slot = 1, n do
      local sources = { GetLootSourceInfo(slot) }
      for i = 1, #sources, 2 do
        local guid = sources[i]
        local npcId = extractCreatureNpcId(guid)
        if npcId then
          foundAny = true
          if not seenCorpseGuids[guid] then
            seenCorpseGuids[guid] = true
            if ns.RecordMobKill and ns.RecordMobKill(npcId) then
              changed = true
            end
            if ns.TelemetryOnMobLooted then
              ns.TelemetryOnMobLooted(npcId, lootedItems)
            end
          end
        end
      end
    end
  end

  if not foundAny and UnitGUID and UnitIsDead and UnitIsDead("target") then
    local guid = UnitGUID("target")
    local npcId = extractCreatureNpcId(guid)
    if npcId and not seenCorpseGuids[guid] then
      seenCorpseGuids[guid] = true
      if ns.RecordMobKill and ns.RecordMobKill(npcId) then
        changed = true
      end
      if ns.TelemetryOnMobLooted then
        ns.TelemetryOnMobLooted(npcId, lootedItems)
      end
    end
  end

  return changed
end

events:SetScript("OnEvent", function(_, event, arg1)
  if event == "LOOT_OPENED" then
    if recordLootedCorpses() then
      ns.RefreshUI()
    end
    return
  end
  if event == "QUEST_TURNED_IN" and arg1 and ns.MarkRepeatableQuestTurnedIn then
    ns.MarkRepeatableQuestTurnedIn(arg1)
  end
  if event == "TRAINER_CLOSED" then
    local db = ns.InitDB()
    local lvl = UnitLevel("player") or 1
    if lvl > (db.lastTrainedLevel or 0) then
      db.lastTrainedLevel = lvl
    end
  end
  ns.RefreshUI()
end)
