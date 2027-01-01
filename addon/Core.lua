-- Core.lua: Namespace bootstrap, guide registry, saved state, and slash commands.
local addonName, ns = ...

ns.name = addonName or "ForeverGuide"
ns.guides = {}
ns.guideOrder = {}

function ns.RegisterGuide(guide)
  if type(guide) ~= "table" or not guide.id then
    return
  end
  if not ns.guides[guide.id] then
    ns.guideOrder[#ns.guideOrder + 1] = guide.id
  end
  ns.guides[guide.id] = guide
end

function ns.InitDB()
  if type(ForeverGuideCharDB) ~= "table" then
    ForeverGuideCharDB = {}
  end
  local db = ForeverGuideCharDB
  db.manualDone = db.manualDone or {}
  db.dropKills = db.dropKills or {}
  db.lastTrainedLevel = db.lastTrainedLevel or 0
  db.visibleUpcoming = db.visibleUpcoming or 3
  if db.autoAccept == nil then
    db.autoAccept = true
  end
  if db.autoTurnin == nil then
    db.autoTurnin = true
  end
  return db
end

function ns.GetPlayerContext()
  local _, raceToken = UnitRace("player")
  local _, classToken = UnitClass("player")
  local faction = UnitFactionGroup("player")
  local level = UnitLevel("player") or 1

  -- Normalize class token (e.g. "MAGE" -> "Mage") to match compiled schema
  local className = classToken and (classToken:sub(1, 1):upper() .. classToken:sub(2):lower()) or ""
  return {
    race = raceToken or "",
    class = className,
    faction = faction or "Alliance",
    level = level,
  }
end

-- Returns the player's current rank for a profession/skill (0 if not learned).
-- Supports both modern GetProfessions/GetProfessionInfo (by skillLine ID or name)
-- and Classic GetNumSkillLines/GetSkillLineInfo (by name).
function ns.GetPlayerSkillRank(skillId, skillName)
  if GetProfessions and GetProfessionInfo then
    local profs = { GetProfessions() }
    for i = 1, #profs do
      local idx = profs[i]
      if idx then
        local name, _, skillLevel, _, _, _, skillLine = GetProfessionInfo(idx)
        if (skillId and skillLine == skillId) or (skillName and name == skillName) then
          return skillLevel or 0
        end
      end
    end
  end
  if GetNumSkillLines and GetSkillLineInfo then
    local n = GetNumSkillLines() or 0
    for i = 1, n do
      local name, isHeader, _, skillRank = GetSkillLineInfo(i)
      if not isHeader and skillName and name == skillName then
        return skillRank or 0
      end
    end
  end
  return 0
end

local function listContains(list, value)
  if not list then return true end
  for i = 1, #list do
    if list[i] == value then return true end
  end
  return false
end

function ns.GuideMatchesPlayer(guide, ctx)
  if guide.faction ~= "Both" and guide.faction ~= ctx.faction then
    return false
  end
  if guide.races and not listContains(guide.races, ctx.race) then
    return false
  end
  if guide.classes and not listContains(guide.classes, ctx.class) then
    return false
  end
  return true
end

function ns.PickDefaultGuide()
  local ctx = ns.GetPlayerContext()
  local best = nil
  local bestScore = -1
  for i = 1, #ns.guideOrder do
    local g = ns.guides[ns.guideOrder[i]]
    if g and ns.GuideMatchesPlayer(g, ctx) then
      local score = 0
      if ctx.level >= g.minLevel and ctx.level <= g.maxLevel then
        score = score + 100
      end
      if g.races then score = score + 10 end
      if score > bestScore then
        bestScore = score
        best = g
      end
    end
  end
  return best
end

function ns.GetActiveGuide()
  local db = ns.InitDB()
  if db.activeGuideId and ns.guides[db.activeGuideId] then
    return ns.guides[db.activeGuideId]
  end
  local picked = ns.PickDefaultGuide()
  if picked then
    db.activeGuideId = picked.id
  end
  return picked
end

function ns.SetActiveGuide(guideId)
  if not ns.guides[guideId] then
    return false
  end
  local db = ns.InitDB()
  db.activeGuideId = guideId
  if ns.RefreshUI then ns.RefreshUI() end
  return true
end

function ns.TaskKey(guideId, stepId, taskIdx)
  return guideId .. ":" .. stepId .. ":" .. tostring(taskIdx)
end

function ns.ToggleManualTask(guideId, stepId, taskIdx)
  local db = ns.InitDB()
  local key = ns.TaskKey(guideId, stepId, taskIdx)
  db.manualDone[key] = not db.manualDone[key]
  if ns.TelemetryOnManualAction then
    ns.TelemetryOnManualAction("toggle", guideId, stepId, taskIdx)
  end
  if ns.RefreshUI then ns.RefreshUI() end
end

function ns.SkipStep(guideId, step)
  local db = ns.InitDB()
  if ns.TelemetryOnManualAction then
    ns.TelemetryOnManualAction("skip", guideId, step.id)
  end
  ns._lastSkippedStepKey = guideId .. ":" .. tostring(step.id)
  for i = 1, #step.tasks do
    db.manualDone[ns.TaskKey(guideId, step.id, i)] = true
  end
  if ns.RefreshUI then ns.RefreshUI() end
end

if SlashCmdList then
  SLASH_FOREVERGUIDE1 = "/fg"
  SLASH_FOREVERGUIDE2 = "/foreverguide"
  SlashCmdList["FOREVERGUIDE"] = function(msg)
    local cmd, rest = (msg or ""):match("^%s*(%S*)%s*(.-)%s*$")
    cmd = cmd:lower()
    if cmd == "list" then
      print("|cff66ccffForeverGuide|r available guides:")
      for i = 1, #ns.guideOrder do
        local g = ns.guides[ns.guideOrder[i]]
        print(string.format("  |cffffff00%s|r — %s (%s, %d-%d)", g.id, g.title, g.faction, g.minLevel, g.maxLevel))
      end
    elseif cmd == "load" and rest ~= "" then
      if ns.SetActiveGuide(rest) then
        print("|cff66ccffForeverGuide|r loaded: " .. ns.guides[rest].title)
      else
        print("|cff66ccffForeverGuide|r unknown guide id: " .. rest)
      end
    elseif cmd == "skip" then
      local g = ns.GetActiveGuide()
      if g and ns.GetVisibleSteps then
        local steps = ns.GetVisibleSteps(g, 1)
        if steps[1] then ns.SkipStep(g.id, steps[1]) end
      end
    elseif cmd == "reset" then
      local db = ns.InitDB()
      db.manualDone = {}
      if ns.RefreshUI then ns.RefreshUI() end
      print("|cff66ccffForeverGuide|r cleared manual progress.")
    elseif cmd == "autoaccept" then
      local db = ns.InitDB()
      local arg = rest:lower()
      if arg == "on" then
        db.autoAccept = true
      elseif arg == "off" then
        db.autoAccept = false
      else
        db.autoAccept = not db.autoAccept
      end
      print("|cff66ccffForeverGuide|r auto-accept: " .. (db.autoAccept and "|cff44ff66ON|r" or "|cffff5555OFF|r"))
    elseif cmd == "autoturnin" then
      local db = ns.InitDB()
      local arg = rest:lower()
      if arg == "on" then
        db.autoTurnin = true
      elseif arg == "off" then
        db.autoTurnin = false
      else
        db.autoTurnin = not db.autoTurnin
      end
      print("|cff66ccffForeverGuide|r auto-turnin: " .. (db.autoTurnin and "|cff44ff66ON|r" or "|cffff5555OFF|r"))
    elseif cmd == "debug" or cmd == "dump" then
      if ns.ShowDebugDialog then
        ns.ShowDebugDialog()
      elseif ns.BuildDebugReport then
        print(ns.BuildDebugReport())
      end
    elseif cmd == "telemetry" or cmd == "tel" then
      local arg = rest:lower()
      if arg == "on" then
        if ns.SetTelemetryEnabled then ns.SetTelemetryEnabled(true) end
        print("|cff66ccffForeverGuide|r telemetry: |cff44ff66ON|r")
      elseif arg == "off" then
        if ns.SetTelemetryEnabled then ns.SetTelemetryEnabled(false) end
        print("|cff66ccffForeverGuide|r telemetry: |cffff5555OFF|r")
      elseif arg == "clear" then
        if ns.ClearTelemetryDB then ns.ClearTelemetryDB() end
        print("|cff66ccffForeverGuide|r telemetry cleared.")
      elseif ns.GetTelemetryStats then
        local st = ns.GetTelemetryStats()
        print(string.format(
          "|cff66ccffForeverGuide|r telemetry: %s | %d sessions, %d steps, %d quests, %d combats, %d deaths, %d transits, %d track pts (%d maps)",
          st.enabled and "|cff44ff66ON|r" or "|cffff5555OFF|r",
          st.sessions, st.steps, st.quests, st.combats, st.deaths, st.transits, st.trackPoints, st.maps
        ))
        print("  SavedVariables: WTF/Account/<ACCOUNT>/SavedVariables/ForeverGuide.lua (ForeverGuideTelemetryDB)")
      end
    elseif cmd == "show" or cmd == "" then
      if ns.mainFrame then
        if ns.mainFrame:IsShown() then ns.mainFrame:Hide() else ns.mainFrame:Show() end
      end
    else
      print("|cff66ccffForeverGuide|r commands: /fg [show|list|load <id>|skip|reset|autoaccept|autoturnin|debug|telemetry]")
    end
  end
end
