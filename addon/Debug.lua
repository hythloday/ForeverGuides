-- Debug.lua: Diagnostic report generator and copyable text dialog (/fg debug).
local _, ns = ...

local function getMapName(mapId)
  if not mapId then return "nil" end
  if C_Map and C_Map.GetMapInfo then
    local info = C_Map.GetMapInfo(mapId)
    if info and info.name then
      return info.name
    end
  end
  return "Map " .. tostring(mapId)
end

local function fmtCoords(x, y)
  if not x or not y then return "nil" end
  return string.format("%.2f, %.2f (%.4f, %.4f)", x * 100, y * 100, x, y)
end

local function fmtDist(pm, px, py, wp)
  if not wp or not pm or not px or not py then return nil end
  local d = ns.GetVectorToTarget(pm, px, py, wp.mapId, wp.x, wp.y)
  if not d then return "unreachable" end
  return string.format("%d yd", math.floor(d + 0.5))
end

local function fmtWaypoint(wp, pm, px, py)
  if not wp then return "none" end
  local parts = {
    string.format("mapId=%s (%s) @ %.2f, %.2f", tostring(wp.mapId), getMapName(wp.mapId), (wp.x or 0) * 100, (wp.y or 0) * 100),
  }
  local distStr = fmtDist(pm, px, py, wp)
  if distStr then
    parts[#parts + 1] = "dist=" .. distStr
  end
  if wp.spots and #wp.spots > 0 then
    parts[#parts + 1] = "spots=" .. tostring(#wp.spots)
  end
  if wp.radius then
    parts[#parts + 1] = "r=" .. tostring(wp.radius)
  end
  return table.concat(parts, " | ")
end

local function fmtList(list)
  local out = {}
  for i = 1, #list do
    out[i] = tostring(list[i])
  end
  return table.concat(out, ",")
end

local function fmtOnlyIfSpec(cond)
  if not cond then return "none" end
  local parts = {}
  if cond.races then parts[#parts + 1] = "races={" .. fmtList(cond.races) .. "}" end
  if cond.classes then parts[#parts + 1] = "classes={" .. fmtList(cond.classes) .. "}" end
  if cond.skills then
    local skParts = {}
    for i = 1, #cond.skills do
      local sk = cond.skills[i]
      skParts[#skParts + 1] = tostring(sk.name or sk.id) .. ">=" .. tostring(sk.minRank or 1)
    end
    parts[#parts + 1] = "skills={" .. table.concat(skParts, ",") .. "}"
  end
  if cond.minLevel then parts[#parts + 1] = "minLevel=" .. tostring(cond.minLevel) end
  if cond.maxLevel then parts[#parts + 1] = "maxLevel=" .. tostring(cond.maxLevel) end
  if cond.questsCompleted then parts[#parts + 1] = "questsCompleted={" .. fmtList(cond.questsCompleted) .. "}" end
  if cond.questsNotCompleted then parts[#parts + 1] = "questsNotCompleted={" .. fmtList(cond.questsNotCompleted) .. "}" end
  if cond.questsActive then parts[#parts + 1] = "questsActive={" .. fmtList(cond.questsActive) .. "}" end
  return (#parts > 0) and table.concat(parts, ", ") or "empty"
end

local function getQuestLogEntries()
  local entries = {}
  if C_QuestLog and C_QuestLog.GetNumQuestLogEntries and C_QuestLog.GetInfo then
    local n = C_QuestLog.GetNumQuestLogEntries() or 0
    for i = 1, n do
      local info = C_QuestLog.GetInfo(i)
      if info and not info.isHeader and info.questID and info.questID > 0 then
        local isComp = info.isComplete
        if isComp == nil and C_QuestLog.IsComplete then
          isComp = C_QuestLog.IsComplete(info.questID)
        end
        entries[#entries + 1] = {
          questId = info.questID,
          title = info.title or "?",
          level = info.level or 0,
          isComplete = isComp == true or isComp == 1,
        }
      end
    end
  elseif GetNumQuestLogEntries and GetQuestLogTitle then
    local n = GetNumQuestLogEntries() or 0
    for i = 1, n do
      local title, level, _, isHeader, _, isComplete, _, questId = GetQuestLogTitle(i)
      if not isHeader and questId and questId > 0 then
        entries[#entries + 1] = {
          questId = questId,
          title = title or "?",
          level = level or 0,
          isComplete = isComplete == 1 or isComplete == true,
        }
      end
    end
  end
  return entries
end

local function buildGuideQuestIndex(guide)
  local idx = {}
  if not guide or not guide.steps then return idx end
  for si = 1, #guide.steps do
    local st = guide.steps[si]
    if st.tasks then
      for ti = 1, #st.tasks do
        local t = st.tasks[ti]
        if t.questId then
          local list = idx[t.questId]
          if not list then
            list = {}
            idx[t.questId] = list
          end
          list[#list + 1] = st.id .. "(" .. tostring(t.type) .. ")"
        end
      end
    end
  end
  return idx
end

local function explainPrecedingStep(guideId, step, db)
  local stepOk, stepReason = ns.EvalOnlyIf(step.onlyIf)
  if not stepOk then
    return "step onlyIf SKIP (" .. tostring(stepReason) .. ")"
  end
  local applicable = 0
  local filtered = 0
  local manualCount = 0
  local total = step.tasks and #step.tasks or 0
  for i = 1, total do
    local t = step.tasks[i]
    if ns.EvalOnlyIf(t.onlyIf, t) then
      applicable = applicable + 1
      if db.manualDone[ns.TaskKey(guideId, step.id, i)] then
        manualCount = manualCount + 1
      end
    else
      filtered = filtered + 1
    end
  end
  if applicable == 0 then
    return string.format("all %d tasks filtered by onlyIf", filtered)
  end
  if manualCount > 0 then
    return string.format("complete (%d applicable, %d filtered, %d manualDone)", applicable, filtered, manualCount)
  end
  return string.format("complete (%d applicable, %d filtered)", applicable, filtered)
end

function ns.BuildDebugReport()
  local lines = {}
  local function add(s)
    lines[#lines + 1] = s
  end

  add("=== ForeverGuide Debug Report ===")

  -- Build / Addon info
  local gameBuild = "unknown"
  if GetBuildInfo then
    local v, b, _, toc = GetBuildInfo()
    gameBuild = string.format("%s (build %s, toc %s)", tostring(v), tostring(b), tostring(toc))
  end
  add("Addon: " .. tostring(ns.name) .. " | Game: " .. gameBuild)

  -- Player context
  local ctx = ns.GetPlayerContext()
  local curXp = (UnitXP and UnitXP("player")) or 0
  local maxXp = (UnitXPMax and UnitXPMax("player")) or 0
  add(string.format("Player: %s %s (%s) | Lvl %d (XP %d/%d)",
    tostring(ctx.race), tostring(ctx.class), tostring(ctx.faction), ctx.level, curXp, maxXp))

  -- Location
  local pm, px, py = ns.GetPlayerPos()
  local zone = (GetRealZoneText and GetRealZoneText()) or (GetZoneText and GetZoneText()) or ""
  local subzone = (GetSubZoneText and GetSubZoneText()) or ""
  local bind = (GetBindLocation and GetBindLocation()) or ""
  local onTaxi = (UnitOnTaxi and UnitOnTaxi("player")) and true or false
  local facing = (GetPlayerFacing and GetPlayerFacing()) or nil
  add(string.format("Location: %s (mapId=%s) @ %s",
    getMapName(pm), tostring(pm), fmtCoords(px, py)))
  add(string.format("Zone: %s / %s | Bind: %s | OnTaxi: %s | Facing: %s",
    zone ~= "" and zone or "?", subzone ~= "" and subzone or "-", bind ~= "" and bind or "?",
    tostring(onTaxi), facing and string.format("%.2f rad", facing) or "nil"))

  -- DB & Guide info
  local db = ns.InitDB()
  local guide = ns.GetActiveGuide()
  if not guide then
    add("Guide: NONE LOADED")
    return table.concat(lines, "\n")
  end

  add(string.format("Guide: %s (\"%s\", %s, Lvl %d-%d, %d steps)",
    tostring(guide.id), tostring(guide.title), tostring(guide.faction),
    guide.minLevel or 0, guide.maxLevel or 0, guide.steps and #guide.steps or 0))
  if guide.meta then
    add(string.format("Guide Meta: compiledAt=%s | commit=%s | gameBuild=%s",
      tostring(guide.meta.compiledAt), tostring(guide.meta.questieDbCommit), tostring(guide.meta.gameBuild)))
  end

  local guideManualKeys = {}
  local prefix = guide.id .. ":"
  for k, v in pairs(db.manualDone) do
    if v and type(k) == "string" and k:sub(1, #prefix) == prefix then
      guideManualKeys[#guideManualKeys + 1] = k:sub(#prefix + 1)
    end
  end
  table.sort(guideManualKeys)
  add(string.format("DB: lastTrainedLevel=%d | autoAccept=%s | autoTurnin=%s | visibleUpcoming=%d | manualDone(this guide)=%d",
    db.lastTrainedLevel or 0, tostring(db.autoAccept), tostring(db.autoTurnin), db.visibleUpcoming or 3, #guideManualKeys))
  if #guideManualKeys > 0 then
    local shown = {}
    local cap = math.min(#guideManualKeys, 25)
    for i = 1, cap do shown[i] = guideManualKeys[i] end
    local extra = (#guideManualKeys > cap) and (" ... +" .. tostring(#guideManualKeys - cap) .. " more") or ""
    add("ManualDone keys: " .. table.concat(shown, ", ") .. extra)
  end

  -- Active & upcoming steps
  local visible = ns.GetVisibleSteps(guide, 1 + math.max(db.visibleUpcoming or 3, 4))
  local active = visible[1]
  if not active then
    add("")
    add("--- Active Step ---")
    add("NONE (all steps complete or skipped; nextGuide=" .. tostring(guide.nextGuide) .. ")")
  else
    local activeIdx = nil
    for i = 1, #guide.steps do
      if guide.steps[i] == active then
        activeIdx = i
        break
      end
    end

    add("")
    add(string.format("--- Active Step (%s / %d) ---", tostring(activeIdx or "?"), #guide.steps))
    add(string.format("Step: %s | Title: \"%s\" | Displayed: \"%s\"",
      tostring(active.id), tostring(active.title), ns.FormatStepTitle(active, guide.id)))
    if active.onlyIf then
      local sOk, sReason = ns.EvalOnlyIf(active.onlyIf)
      add(string.format("Step onlyIf: %s (%s)%s",
        sOk and "PASS" or "SKIP", fmtOnlyIfSpec(active.onlyIf), sReason and (" -> " .. sReason) or ""))
    end
    add("Step Waypoint: " .. fmtWaypoint(active.waypoint, pm, px, py))
    if active.note and active.note ~= "" then
      add(string.format("Step Note: \"%s\"%s", active.note, active.noteOnComplete and " [noteOnComplete]" or ""))
    end

    local tasks = active.tasks or {}
    add(string.format("Tasks (%d total):", #tasks))
    for ti = 1, #tasks do
      local task = tasks[ti]
      local ok, reason = ns.EvalOnlyIf(task.onlyIf, task)
      local hdr = string.format("  [%d] %s", ti, tostring(task.type))
      if task.questId then hdr = hdr .. " | q=" .. tostring(task.questId) end
      if task.parentQuestId then hdr = hdr .. " | parent=" .. tostring(task.parentQuestId) end
      if task.label then hdr = hdr .. " | \"" .. tostring(task.label) .. "\"" end
      if task.npcName then
        hdr = hdr .. " | npc=" .. tostring(task.npcName) .. (task.npcId and (" (" .. tostring(task.npcId) .. ")") or "")
      end
      if task.itemId then hdr = hdr .. " | item=" .. tostring(task.itemId) end
      if task.destMapId then
        hdr = hdr .. string.format(" | destMapId=%s (%s)", tostring(task.destMapId), getMapName(task.destMapId))
      end
      if task.repeatable then hdr = hdr .. " | REPEATABLE" end
      if task.optional then hdr = hdr .. " | OPTIONAL" end
      add(hdr)

      if task.onlyIf then
        add(string.format("      onlyIf: %s [%s]%s",
          ok and "PASS" or "SKIP", fmtOnlyIfSpec(task.onlyIf), reason and (" -> " .. reason) or ""))
      end

      if ok then
        local done, status, blocked = ns.EvalTask(guide.id, active, ti, task)
        local isManual = db.manualDone[ns.TaskKey(guide.id, active.id, ti)] == true
        local evalParts = {
          done and "DONE" or (blocked and "BLOCKED" or "INCOMPLETE"),
        }
        if status then evalParts[#evalParts + 1] = "status=\"" .. tostring(status) .. "\"" end
        if isManual then evalParts[#evalParts + 1] = "manualDone=true" end
        if task.questId then
          local onQ = C_QuestLog and C_QuestLog.IsOnQuest and C_QuestLog.IsOnQuest(task.questId) or false
          local compQ = C_QuestLog and C_QuestLog.IsQuestFlaggedCompleted and C_QuestLog.IsQuestFlaggedCompleted(task.questId) or false
          local readyQ = C_QuestLog and C_QuestLog.IsComplete and C_QuestLog.IsComplete(task.questId) or false
          evalParts[#evalParts + 1] = string.format("onQuest=%s flaggedComp=%s isComplete=%s",
            tostring(onQ), tostring(compQ), tostring(readyQ))
          if task.repeatable then
            local repDone = ns.repeatableTurnedIn and ns.repeatableTurnedIn[task.questId] == true or false
            evalParts[#evalParts + 1] = "repTurnedIn=" .. tostring(repDone)
          end
        end
        add("      eval: " .. table.concat(evalParts, " | "))

        if task.questId and task.type == "complete" and not done and C_QuestLog and C_QuestLog.GetQuestObjectives then
          local objs = C_QuestLog.GetQuestObjectives(task.questId)
          if objs and #objs > 0 then
            for oi = 1, #objs do
              local o = objs[oi]
              add(string.format("      obj[%d]: %s (%d/%d, finished=%s)",
                oi, tostring(o.text or ""), o.numFulfilled or 0, o.numRequired or 0, tostring(o.finished == true)))
            end
          end
        end

        if task.waypoint then
          add("      wp: " .. fmtWaypoint(task.waypoint, pm, px, py))
        end
      end
    end

    -- Arrow target resolution trace
    add("")
    add("--- Arrow Target Resolution ---")
    local trace = {}
    local target = ns.ResolveArrowTarget(guide, active, trace)
    add(string.format("Branch: %s (incomplete=%d, required=%d, allHubTasks=%s)",
      tostring(trace.branch), trace.incompleteCount or 0, trace.incompleteRequiredCount or 0, tostring(trace.allHubTasks)))
    if trace.candidates and #trace.candidates > 0 then
      local candHeader = (trace.branch == "merged_camp_nearest_objective") and "Merged Task Candidates:" or "Hub Candidates:"
      add(candHeader)
      for ci = 1, #trace.candidates do
        local c = trace.candidates[ci]
        local mark = (c.task == trace.selectedTask) and " [SELECTED]" or ""
        local dStr = c.dist and string.format("%d yd", math.floor(c.dist + 0.5)) or "n/a"
        local cLbl = c.label or ns.FormatArrowTaskLabel(c.task)
        local cWp = c.wp or c.task.waypoint
        add(string.format("  - q=%s \"%s\" -> %s (dist=%s)%s",
          tostring(c.task.questId or "-"), cLbl,
          fmtWaypoint(cWp, pm, px, py), dStr, mark))
      end
    end
    if trace.objectiveCandidates and #trace.objectiveCandidates > 0 then
      add("Incomplete Objective Candidates:")
      for ci = 1, #trace.objectiveCandidates do
        local c = trace.objectiveCandidates[ci]
        local mark = (c.index == trace.objectiveIndex) and " [SELECTED]" or ""
        local dStr = c.dist and string.format("%d yd", math.floor(c.dist + 0.5)) or "n/a"
        add(string.format("  - obj[%d] \"%s\" -> %s (dist=%s)%s",
          c.index, tostring(c.text), fmtWaypoint(c.waypoint, pm, px, py), dStr, mark))
      end
    end
    if trace.spotCount and trace.spotCount > 0 then
      add(string.format("Spot Selection: %d spots | picked=#%s (dist=%s)",
        trace.spotCount, tostring(trace.pickedSpotIdx or "centroid"),
        trace.pickedSpotDist and string.format("%d yd", math.floor(trace.pickedSpotDist + 0.5)) or "n/a"))
    end
    if target then
      local extraFlags = target.keepDistance and ", keepDistance=true" or ""
      add(string.format("Resolved Target: \"%s\" -> mapId=%s (%s) @ %s (radius=%s%s)",
        tostring(target.label), tostring(target.mapId), getMapName(target.mapId),
        fmtCoords(target.x, target.y), tostring(target.radius), extraFlags))
      local d, dNorth, dWest = ns.GetVectorToTarget(pm, px, py, target.mapId, target.x, target.y)
      if d then
        add(string.format("Vector: dist=%d yd (dNorth=%.1f, dWest=%.1f)", math.floor(d + 0.5), dNorth, dWest))
      else
        add("Vector: unreachable (different continent/instance or missing player pos)")
      end
    else
      add("Resolved Target: NONE")
    end

    -- Preceding steps summary
    if activeIdx and activeIdx > 1 then
      local startIdx = math.max(1, activeIdx - 5)
      add("")
      add(string.format("--- Preceding Steps (showing %d..%d of %d before active) ---",
        startIdx, activeIdx - 1, activeIdx - 1))
      for i = startIdx, activeIdx - 1 do
        local st = guide.steps[i]
        add(string.format("  [%d] %s \"%s\" -> %s",
          i, tostring(st.id), tostring(st.title), explainPrecedingStep(guide.id, st, db)))
      end
    end

    -- Upcoming visible steps
    if #visible > 1 then
      add("")
      add("--- Upcoming Visible Steps ---")
      for vi = 2, #visible do
        local st = visible[vi]
        local incSummary = {}
        if st.tasks then
          for ti = 1, #st.tasks do
            local t = st.tasks[ti]
            if ns.EvalOnlyIf(t.onlyIf, t) then
              local done = ns.EvalTask(guide.id, st, ti, t)
              if not done then
                local tag = tostring(t.type) .. (t.questId and (" q=" .. tostring(t.questId)) or "")
                incSummary[#incSummary + 1] = tag
              end
            end
          end
        end
        add(string.format("  Next %d: %s \"%s\" | wp=%s | incomplete: %s",
          vi - 1, tostring(st.id), ns.FormatStepTitle(st, guide.id),
          fmtWaypoint(st.waypoint, pm, px, py),
          (#incSummary > 0) and table.concat(incSummary, ", ") or "none"))
      end
    end
  end

  -- Current Quest Log
  local qlog = getQuestLogEntries()
  local guideIdx = buildGuideQuestIndex(guide)
  add("")
  add(string.format("--- Current Quest Log (%d quests) ---", #qlog))
  if #qlog == 0 then
    add("  (empty or unavailable)")
  else
    for i = 1, #qlog do
      local q = qlog[i]
      local refs = guideIdx[q.questId]
      local refStr = refs and ("in guide: " .. table.concat(refs, ", ")) or "NOT IN ACTIVE GUIDE"
      add(string.format("  q=%d \"%s\" (Lvl %d, %s) | %s",
        q.questId, tostring(q.title), q.level or 0, q.isComplete and "complete" or "in_progress", refStr))
    end
  end

  return table.concat(lines, "\n")
end

-- Copyable in-game debug dialog
if not CreateFrame then return end

local debugFrame = nil
local editBox = nil
local scrollFrame = nil

local function populateAndFocus()
  if not editBox then return end
  local report = ns.BuildDebugReport()
  editBox:SetText(report)
  editBox:SetCursorPosition(0)
  editBox:HighlightText()
  editBox:SetFocus()
  if scrollFrame then
    if scrollFrame.UpdateScrollChildRect then
      scrollFrame:UpdateScrollChildRect()
    end
    scrollFrame:SetVerticalScroll(0)
  end
end

local function createDebugDialog()
  local f = CreateFrame("Frame", "ForeverGuideDebugFrame", UIParent, "BackdropTemplate")
  f:SetSize(640, 480)
  f:SetPoint("CENTER", UIParent, "CENTER", 0, 0)
  f:SetFrameStrata("DIALOG")
  f:SetMovable(true)
  f:EnableMouse(true)
  f:RegisterForDrag("LeftButton")
  f:SetScript("OnDragStart", f.StartMoving)
  f:SetScript("OnDragStop", f.StopMovingOrSizing)
  f:SetBackdrop({
    bgFile = "Interface\\Tooltips\\UI-Tooltip-Background",
    edgeFile = "Interface\\Tooltips\\UI-Tooltip-Border",
    tile = true, tileSize = 16, edgeSize = 14,
    insets = { left = 4, right = 4, top = 4, bottom = 4 },
  })
  f:SetBackdropColor(0.05, 0.06, 0.08, 0.95)
  f:SetBackdropBorderColor(0.45, 0.50, 0.60, 0.95)
  f:Hide()

  if UISpecialFrames then
    table.insert(UISpecialFrames, "ForeverGuideDebugFrame")
  end

  local title = f:CreateFontString(nil, "OVERLAY", "GameFontNormalLarge")
  title:SetPoint("TOPLEFT", f, "TOPLEFT", 12, -10)
  title:SetText("ForeverGuide Debug Report")

  local hint = f:CreateFontString(nil, "OVERLAY", "GameFontHighlightSmall")
  hint:SetPoint("TOPLEFT", title, "BOTTOMLEFT", 0, -2)
  hint:SetText("|cffaaaaaaPress Ctrl+C to copy, then paste into your session. Press Esc to close.|r")

  local closeBtn = CreateFrame("Button", nil, f, "UIPanelButtonTemplate")
  closeBtn:SetSize(64, 22)
  closeBtn:SetPoint("TOPRIGHT", f, "TOPRIGHT", -10, -10)
  closeBtn:SetText("Close")
  closeBtn:SetScript("OnClick", function() f:Hide() end)

  local selectBtn = CreateFrame("Button", nil, f, "UIPanelButtonTemplate")
  selectBtn:SetSize(78, 22)
  selectBtn:SetPoint("RIGHT", closeBtn, "LEFT", -6, 0)
  selectBtn:SetText("Select All")
  selectBtn:SetScript("OnClick", function()
    if editBox then
      editBox:SetFocus()
      editBox:HighlightText()
    end
  end)

  local refreshBtn = CreateFrame("Button", nil, f, "UIPanelButtonTemplate")
  refreshBtn:SetSize(68, 22)
  refreshBtn:SetPoint("RIGHT", selectBtn, "LEFT", -6, 0)
  refreshBtn:SetText("Refresh")
  refreshBtn:SetScript("OnClick", populateAndFocus)

  local sf = CreateFrame("ScrollFrame", "ForeverGuideDebugScrollFrame", f, "UIPanelScrollFrameTemplate")
  sf:SetPoint("TOPLEFT", f, "TOPLEFT", 12, -48)
  sf:SetPoint("BOTTOMRIGHT", f, "BOTTOMRIGHT", -32, 12)

  local eb = CreateFrame("EditBox", "ForeverGuideDebugEditBox", sf)
  eb:SetMultiLine(true)
  eb:SetAutoFocus(false)
  eb:SetFontObject("GameFontHighlightSmall")
  eb:SetWidth(584)
  eb:SetScript("OnEscapePressed", function() f:Hide() end)
  sf:SetScrollChild(eb)

  sf:SetScript("OnMouseDown", function()
    eb:SetFocus()
  end)

  debugFrame = f
  scrollFrame = sf
  editBox = eb
  ns.debugFrame = f
  return f
end

function ns.ShowDebugDialog()
  if not debugFrame then
    createDebugDialog()
  end
  debugFrame:Show()
  populateAndFocus()
end
