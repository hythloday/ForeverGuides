-- Engine.lua: Pure step/task evaluation and arrow-target resolution (Interface 16001).
local _, ns = ...

local function listContains(list, val)
  for i = 1, #list do
    if list[i] == val then return true end
  end
  return false
end

function ns.GetPlayerPos()
  if not C_Map or not C_Map.GetBestMapForUnit then return nil, nil, nil end
  local mapId = C_Map.GetBestMapForUnit("player")
  if not mapId or (issecretvalue and issecretvalue(mapId)) then return nil, nil, nil end
  local pos = C_Map.GetPlayerMapPosition(mapId, "player")
  if not pos or (issecretvalue and issecretvalue(pos)) then return mapId, nil, nil end
  local x, y = pos:GetXY()
  if issecretvalue and (issecretvalue(x) or issecretvalue(y)) then
    return mapId, nil, nil
  end
  return mapId, x, y
end

local tmpPosA = CreateVector2D and CreateVector2D(0, 0) or { x = 0, y = 0 }
local tmpPosB = CreateVector2D and CreateVector2D(0, 0) or { x = 0, y = 0 }

-- Returns: distYards, dNorth, dWest (all in yards), or nil if unreachable (e.g. different continent/instance).
function ns.GetVectorToTarget(pm, px, py, targetMapId, tx, ty)
  if not pm or not px or not py or not targetMapId or not tx or not ty then
    return nil, nil, nil
  end

  if C_Map and C_Map.GetWorldPosFromMapPos then
    tmpPosA.x, tmpPosA.y = px, py
    tmpPosB.x, tmpPosB.y = tx, ty
    local pCont, pWorld = C_Map.GetWorldPosFromMapPos(pm, tmpPosA)
    local tCont, tWorld = C_Map.GetWorldPosFromMapPos(targetMapId, tmpPosB)
    if pCont and tCont and pCont == tCont and pWorld and tWorld then
      local pwx, pwy = pWorld.x, pWorld.y
      local twx, twy = tWorld.x, tWorld.y
      if pwx and pwy and twx and twy then
        local dNorth = twx - pwx -- WoW world +X is North
        local dWest = twy - pwy  -- WoW world +Y is West
        return math.sqrt(dNorth * dNorth + dWest * dWest), dNorth, dWest
      end
    end
  end

  if pm ~= targetMapId then
    return nil, nil, nil
  end

  local w, h = 1000, 667
  if C_Map and C_Map.GetMapWorldSize then
    local mw, mh = C_Map.GetMapWorldSize(pm)
    if mw and mw > 0 and mh and mh > 0 then
      w, h = mw, mh
    end
  end
  local dNorth = -(ty - py) * h -- map +Y is South
  local dWest = -(tx - px) * w  -- map +X is East
  return math.sqrt(dNorth * dNorth + dWest * dWest), dNorth, dWest
end

function ns.DistanceYards(mapId, x1, y1, x2, y2)
  local d = ns.GetVectorToTarget(mapId, x1, y1, mapId, x2, y2)
  return d or 0
end

ns.recentlyCompletedQuests = ns.recentlyCompletedQuests or {}
ns.repeatableTurnedIn = ns.repeatableTurnedIn or {}
ns.assumedCompletedQuestId = nil

function ns.MarkQuestCompleted(questId)
  if questId and questId > 0 then
    ns.recentlyCompletedQuests[questId] = (GetTime and GetTime()) or true
  end
end

function ns.ClearRecentlyCompletedQuests()
  ns.recentlyCompletedQuests = {}
end

function ns.MarkRepeatableQuestTurnedIn(questId)
  if questId and questId > 0 then
    ns.repeatableTurnedIn[questId] = true
  end
end

function ns.ClearRepeatableTurnedIn()
  ns.repeatableTurnedIn = {}
end

local function isParentQuestSatisfied(task)
  local pq = task and task.parentQuestId
  if not pq then return false end
  if ns.IsQuestCompleted(pq) then
    return true
  end
  if task.parentStage == "complete"
    and C_QuestLog and C_QuestLog.IsOnQuest and C_QuestLog.IsOnQuest(pq) then
    if C_QuestLog.IsComplete and C_QuestLog.IsComplete(pq) then
      return true
    end
    if C_QuestLog.GetQuestObjectives then
      local objs = C_QuestLog.GetQuestObjectives(pq)
      if objs and #objs > 0 then
        local allDone = true
        for i = 1, #objs do
          if not objs[i].finished then
            allDone = false
            break
          end
        end
        if allDone then return true end
      end
    end
  end
  return false
end

function ns.IsQuestCompleted(questId)
  if not questId then return false end
  if C_QuestLog and C_QuestLog.IsQuestFlaggedCompleted and C_QuestLog.IsQuestFlaggedCompleted(questId) then
    return true
  end
  if ns.assumedCompletedQuestId and ns.assumedCompletedQuestId == questId then
    return true
  end
  local ts = ns.recentlyCompletedQuests and ns.recentlyCompletedQuests[questId]
  if ts then
    if ts == true or not GetTime or (GetTime() - ts) <= 10.0 then
      return true
    end
    ns.recentlyCompletedQuests[questId] = nil
  end
  return false
end

function ns.EvalOnlyIf(cond, task)
  if not cond then return true, nil end
  local ctx = ns.GetPlayerContext()

  if cond.races and not listContains(cond.races, ctx.race) then
    return false, "race " .. tostring(ctx.race) .. " not in {" .. table.concat(cond.races, ",") .. "}"
  end
  if cond.classes and not listContains(cond.classes, ctx.class) then
    return false, "class " .. tostring(ctx.class) .. " not in {" .. table.concat(cond.classes, ",") .. "}"
  end
  if cond.skills then
    for i = 1, #cond.skills do
      local sk = cond.skills[i]
      local reqRank = sk.minRank or 1
      local curRank = ns.GetPlayerSkillRank(sk.id, sk.name)
      if curRank < reqRank then
        return false, string.format("skill %s %d < %d", tostring(sk.name or sk.id), curRank, reqRank)
      end
    end
  end
  if cond.minLevel and ctx.level < cond.minLevel then
    return false, string.format("level %d < minLevel %d", ctx.level, cond.minLevel)
  end
  local keptInLog = false
  if cond.maxLevel and ctx.level > cond.maxLevel then
    local keepInLog = task and (
      ((task.type == "complete" or task.type == "turnin")
        and task.questId
        and C_QuestLog.IsOnQuest(task.questId))
      or (task.parentQuestId and C_QuestLog.IsOnQuest(task.parentQuestId))
    )
    if not keepInLog then
      return false, string.format("level %d > maxLevel %d", ctx.level, cond.maxLevel)
    end
    keptInLog = true
  end
  if cond.questsCompleted then
    for i = 1, #cond.questsCompleted do
      local qid = cond.questsCompleted[i]
      if not ns.IsQuestCompleted(qid) then
        return false, "prereq quest " .. tostring(qid) .. " not completed"
      end
    end
  end
  if cond.questsNotCompleted then
    for i = 1, #cond.questsNotCompleted do
      local qid = cond.questsNotCompleted[i]
      if ns.IsQuestCompleted(qid) then
        return false, "quest " .. tostring(qid) .. " already completed"
      end
    end
  end
  if cond.questsActive then
    for i = 1, #cond.questsActive do
      local qid = cond.questsActive[i]
      if not C_QuestLog.IsOnQuest(qid) then
        return false, "quest " .. tostring(qid) .. " not active"
      end
    end
  end
  if keptInLog then
    return true, string.format("kept in log despite level %d > maxLevel %d", ctx.level, cond.maxLevel)
  end
  return true, nil
end

-- Bayes-optimal extra-kill cutoff N* for an optional item-drop quest starter.
-- Models unknown drop rate p ~ Beta(alpha=1, beta=19) (5% prior mean) and stops
-- once E[p | k misses] * S_q < c_m, where S_q is chain XP surplus over baseline
-- questing rate and c_m is the per-kill XP opportunity cost.
local function getZeroDiff(lvl)
  if lvl <= 7 then return 5
  elseif lvl <= 9 then return 6
  elseif lvl <= 11 then return 7
  elseif lvl <= 15 then return 8
  elseif lvl <= 19 then return 9
  elseif lvl <= 29 then return 11
  elseif lvl <= 39 then return 12
  elseif lvl <= 44 then return 13
  elseif lvl <= 49 then return 14
  elseif lvl <= 54 then return 15
  elseif lvl <= 59 then return 16
  end
  return 17
end

function ns.ComputeDropKillBudget(task, playerLevel)
  if not task or not task.chainXp then return nil end
  local lvl = playerLevel or (UnitLevel and UnitLevel("player")) or 1
  local mobLvl = task.questLevel or lvl
  local baseMobXp = 45 + 5 * lvl
  local zd = getZeroDiff(lvl)
  local diff = mobLvl - lvl
  local mobXp
  if diff <= -zd then
    mobXp = 0
  elseif diff < 0 then
    mobXp = baseMobXp * (1 + diff / zd)
  else
    mobXp = baseMobXp * (1 + 0.05 * math.min(diff, 4))
  end

  local killSec = 30.0
  local guideXpPerKill = 1.35 * baseMobXp
  local guideXpPerSec = guideXpPerKill / killSec
  local cm = math.max(5.0, guideXpPerKill - mobXp)
  local chainTime = task.chainTimeSec or 180
  local sq = (task.chainXp or 0) - guideXpPerSec * chainTime
  if sq <= 0 then
    return 0
  end

  local alpha, beta = 1.0, 19.0
  local nStar = math.floor(alpha * (sq / cm) - (alpha + beta))
  if nStar < 0 then return 0 end
  return nStar
end

function ns.RecordMobKill(npcId)
  if not npcId then return false end
  local guide = ns.GetActiveGuide and ns.GetActiveGuide()
  if not guide then return false end
  local vis = ns.GetVisibleSteps(guide, 1)
  local active = vis[1]
  if not active or not active.tasks then return false end

  local db = ns.InitDB()
  local changed = false
  for ti = 1, #active.tasks do
    local task = active.tasks[ti]
    if task.type == "accept" and task.itemId and task.chainXp and task.npcIds
      and ns.EvalOnlyIf(task.onlyIf, task)
      and listContains(task.npcIds, npcId) then
      local q = task.questId
      local alreadyHas = ns.IsQuestCompleted(q) or (C_QuestLog and C_QuestLog.IsOnQuest and C_QuestLog.IsOnQuest(q))
        or (C_Item and C_Item.GetItemCount and (C_Item.GetItemCount(task.itemId) or 0) >= 1)
      if not alreadyHas then
        local key = ns.TaskKey(guide.id, active.id, ti)
        db.dropKills[key] = (db.dropKills[key] or 0) + 1
        changed = true
      end
    end
  end
  return changed
end

-- Returns: isComplete (bool), statusText (string|nil), isBlockedNotOnQuest (bool)
function ns.EvalTask(guideId, step, taskIdx, task)
  local db = ns.InitDB()
  if db.manualDone[ns.TaskKey(guideId, step.id, taskIdx)] then
    return true, "Done", false
  end

  local t = task.type
  if t == "accept" then
    local q = task.questId
    if ns.IsQuestCompleted(q) or C_QuestLog.IsOnQuest(q) then
      return true, nil, false
    end
    if task.itemId then
      if C_Item and C_Item.GetItemCount and (C_Item.GetItemCount(task.itemId) or 0) >= 1 then
        return false, "In bags - use item", false
      end
      local budget = ns.ComputeDropKillBudget(task)
      local kills = (db.dropKills and db.dropKills[ns.TaskKey(guideId, step.id, taskIdx)]) or 0
      if budget ~= nil then
        if budget > 0 and kills >= budget then
          return true, string.format("Cap reached (%d/%d)", kills, budget), false
        end
        local base = (task.arrowLabel and task.arrowLabel ~= "")
          and ("0/1 - " .. task.arrowLabel)
          or "0/1"
        if budget == 0 then
          return false, base .. " (0 extra)", false
        end
        return false, string.format("%s (%d/%d max)", base, kills, budget), false
      end
      if task.arrowLabel and task.arrowLabel ~= "" then
        return false, "0/1 - " .. task.arrowLabel, false
      end
      return false, "0/1", false
    end
    return false, nil, false

  elseif t == "turnin" then
    if ns.IsQuestCompleted(task.questId)
      or (task.repeatable and ns.repeatableTurnedIn and ns.repeatableTurnedIn[task.questId])
      or isParentQuestSatisfied(task) then
      return true, nil, false
    end
    return false, nil, false

  elseif t == "complete" then
    local q = task.questId
    if ns.IsQuestCompleted(q) then
      return true, nil, false
    end
    if not C_QuestLog.IsOnQuest(q) then
      return false, "Not on quest", true
    end
    local objs = C_QuestLog.GetQuestObjectives and C_QuestLog.GetQuestObjectives(q)
    if task.objIndex and objs and objs[task.objIndex] then
      local o = objs[task.objIndex]
      if o.finished then return true, nil, false end
      if o.numRequired and o.numRequired > 0 and (o.numFulfilled or 0) < o.numRequired then
        return false, string.format("%d/%d", o.numFulfilled or 0, o.numRequired), false
      end
      return false, nil, false
    end
    if C_QuestLog.IsComplete and C_QuestLog.IsComplete(q) then
      return true, nil, false
    end
    if objs and #objs > 0 then
      local parts = {}
      local allDone = true
      for i = 1, #objs do
        local o = objs[i]
        if not o.finished then allDone = false end
        if o.numRequired and o.numRequired > 0 and (o.finished or (o.numFulfilled or 0) < o.numRequired) then
          parts[#parts + 1] = string.format("%d/%d", o.numFulfilled or 0, o.numRequired)
        end
      end
      if allDone then return true, nil, false end
      if #parts > 0 then return false, table.concat(parts, ", "), false end
    end
    return false, nil, false

  elseif t == "goto" then
    if task.destMapId then
      local pm = ns.GetPlayerPos()
      local onTaxi = UnitOnTaxi and UnitOnTaxi("player")
      if pm == task.destMapId and not onTaxi then
        return true, nil, false
      end
      return false, nil, false
    end
    local wp = task.waypoint or step.waypoint
    if wp then
      local pm, px, py = ns.GetPlayerPos()
      if pm == wp.mapId and px and py then
        local d = ns.DistanceYards(pm, px, py, wp.x, wp.y)
        if d <= (wp.radius or 15) then
          return true, nil, false
        end
      end
    end
    return false, nil, false

  elseif t == "xp" then
    local lvl = UnitLevel("player") or 1
    local curXp = (UnitXP and UnitXP("player")) or 0
    local reqXp = task.xp or 0
    if lvl > task.level or (lvl == task.level and curXp >= reqXp) then
      return true, nil, false
    end
    return false, string.format("Lvl %d", lvl), false

  elseif t == "item" then
    if isParentQuestSatisfied(task)
      or (task.questId and (ns.IsQuestCompleted(task.questId)
        or (ns.repeatableTurnedIn and ns.repeatableTurnedIn[task.questId]))) then
      return true, nil, false
    end
    local have = (C_Item and C_Item.GetItemCount and C_Item.GetItemCount(task.itemId)) or 0
    local need = task.count or 1
    if have >= need then
      return true, nil, false
    end
    return false, string.format("%d/%d", have, need), false

  elseif t == "home" then
    local bind = GetBindLocation and GetBindLocation() or ""
    if bind == task.subzone then
      return true, nil, false
    end
    return false, nil, false

  elseif t == "hearth" then
    local pm = ns.GetPlayerPos()
    if pm == task.destMapId then
      return true, nil, false
    end
    return false, nil, false

  elseif t == "fly" then
    local pm = ns.GetPlayerPos()
    local onTaxi = UnitOnTaxi and UnitOnTaxi("player")
    if pm == task.destMapId and not onTaxi then
      return true, nil, false
    end
    return false, nil, false

  elseif t == "train" then
    local lvl = UnitLevel("player") or 1
    local targetEven = math.max((task.onlyIf and task.onlyIf.minLevel) or 0, math.floor(lvl / 2) * 2)
    if targetEven > 0 and (db.lastTrainedLevel or 0) >= targetEven then
      return true, nil, false
    end
    return false, nil, false
  end

  -- fp / note: manual check unless completed via event
  return false, nil, false
end

function ns.IsStepComplete(guideId, step)
  if not ns.EvalOnlyIf(step.onlyIf) then
    return true
  end
  local hasApplicableRequired = false
  for i = 1, #step.tasks do
    local task = step.tasks[i]
    if ns.EvalOnlyIf(task.onlyIf, task) and not task.optional then
      hasApplicableRequired = true
      local done = ns.EvalTask(guideId, step, i, task)
      if not done then
        return false
      end
    end
  end
  if not hasApplicableRequired then
    -- Step only has optional tasks (e.g. Train Class Skills): keep active until all applicable optional tasks are done
    for i = 1, #step.tasks do
      local task = step.tasks[i]
      if ns.EvalOnlyIf(task.onlyIf, task) then
        local done = ns.EvalTask(guideId, step, i, task)
        if not done then
          return false
        end
      end
    end
  end
  return true
end

function ns.GetVisibleSteps(guide, maxCount)
  maxCount = maxCount or 4
  local result = {}
  if not guide or not guide.steps then return result end
  for i = 1, #guide.steps do
    local step = guide.steps[i]
    if ns.EvalOnlyIf(step.onlyIf) and not ns.IsStepComplete(guide.id, step) then
      result[#result + 1] = step
      if #result >= maxCount then
        break
      end
    end
  end
  return result
end

local function pickNearestSpot(wp, pm, px, py, trace)
  if not wp then return nil end
  local tx, ty = wp.x, wp.y
  local pickedSpotIdx = nil
  local pickedSpotDist = nil
  if wp.spots and #wp.spots > 0 and pm == wp.mapId and px and py then
    local bestD = math.huge
    for i = 1, #wp.spots do
      local s = wp.spots[i]
      local d = ns.DistanceYards(pm, px, py, s[1], s[2])
      if d < bestD then
        bestD = d
        tx, ty = s[1], s[2]
        pickedSpotIdx = i
        pickedSpotDist = d
      end
    end
  end
  if trace then
    trace.chosenWaypoint = wp
    trace.spotCount = (wp.spots and #wp.spots) or 0
    trace.pickedSpotIdx = pickedSpotIdx
    trace.pickedSpotDist = pickedSpotDist
  end
  return {
    mapId = wp.mapId,
    x = tx,
    y = ty,
    radius = wp.radius or 15,
  }
end

local function isNpcQuestTask(task)
  return task
    and (task.type == "accept" or task.type == "turnin")
    and task.npcName
    and task.npcName ~= ""
end

local function extractBracketName(str)
  if not str then return nil end
  return str:match("%[([^%]]+)%]")
end

local function normalizeEffortLabel(lbl)
  if not lbl or lbl == "" then return "" end
  if lbl:sub(1, 8) == "Collect " then
    return "Loot " .. lbl:sub(9)
  end
  return lbl
end

local function killTargetMatchesFamily(specific, family)
  local sLow = specific:lower()
  local fLow = family:lower()
  if sLow == fLow then return true end
  -- Strip trailing 's' / 'es' from family (e.g. "murlocs" -> "murloc", "kobolds" -> "kobold")
  local stem = fLow
  if stem:sub(-3) == "ies" and #stem > 4 then
    stem = stem:sub(1, -4) .. "y"
  elseif stem:sub(-3) == "ves" and #stem > 4 then
    stem = stem:sub(1, -4) .. "f"
  elseif stem:sub(-2) == "es" and #stem > 4 then
    stem = stem:sub(1, -3)
  elseif stem:sub(-1) == "s" and #stem > 3 then
    stem = stem:sub(1, -2)
  end
  if #stem >= 4 and sLow:find(stem, 1, true) then
    return true
  end
  -- Also match shared leading family prefix (e.g. "Harvest Watcher" matches "Harvest Golems")
  local fFirst = fLow:match("^(%S+)%s+")
  if fFirst and #fFirst >= 5 and sLow:sub(1, #fFirst + 1) == (fFirst .. " ") then
    return true
  end
  return false
end

local function combineArrowLabels(labels)
  local expanded = {}
  for i = 1, #labels do
    local lbl = normalizeEffortLabel(labels[i])
    if lbl ~= "" then
      if lbl:sub(1, 5) == "Kill " and lbl:find(" & ", 6, true) then
        local rest = lbl:sub(6)
        local pos = 1
        while true do
          local s, e = rest:find(" & ", pos, true)
          local part = s and rest:sub(pos, s - 1) or rest:sub(pos)
          part = part:match("^%s*(.-)%s*$")
          if part ~= "" then
            expanded[#expanded + 1] = "Kill " .. part
          end
          if not s then break end
          pos = e + 1
        end
      else
        expanded[#expanded + 1] = lbl
      end
    end
  end

  local uniq = {}
  local seen = {}
  for i = 1, #expanded do
    local lbl = expanded[i]
    local key = lbl:lower()
    if not seen[key] then
      seen[key] = true
      uniq[#uniq + 1] = lbl
    end
  end

  -- Collapse redundant "Kill <Specific>" entries when a broader "Kill <Family>" is also present
  if #uniq >= 2 then
    local filtered = {}
    for i = 1, #uniq do
      local keep = true
      if uniq[i]:sub(1, 5) == "Kill " then
        local targetA = uniq[i]:sub(6)
        for j = 1, #uniq do
          if i ~= j and uniq[j]:sub(1, 5) == "Kill " then
            local targetB = uniq[j]:sub(6)
            if #targetB <= #targetA and killTargetMatchesFamily(targetA, targetB) then
              keep = false
              break
            end
          end
        end
      end
      if keep then
        filtered[#filtered + 1] = uniq[i]
      end
    end
    uniq = filtered
  end

  if #uniq == 0 then return "" end
  if #uniq == 1 then return uniq[1] end

  local allKill = true
  for i = 1, #uniq do
    if uniq[i]:sub(1, 5) ~= "Kill " then
      allKill = false
      break
    end
  end

  if allKill then
    local joined = "Kill " .. uniq[1]:sub(6) .. " & " .. uniq[2]:sub(6)
    if #uniq == 2 then
      return (#joined <= 38) and joined or (uniq[1] .. " (+1)")
    end
    if #joined <= 32 then
      return joined .. " (+" .. tostring(#uniq - 2) .. ")"
    end
    return uniq[1] .. " (+" .. tostring(#uniq - 1) .. ")"
  end

  local allTalk = true
  for i = 1, #uniq do
    if uniq[i]:sub(1, 8) ~= "Talk to " then
      allTalk = false
      break
    end
  end

  if allTalk then
    local joined = "Talk to " .. uniq[1]:sub(9) .. " & " .. uniq[2]:sub(9)
    if #uniq == 2 then
      return (#joined <= 38) and joined or (uniq[1] .. " (+1)")
    end
    if #joined <= 32 then
      return joined .. " (+" .. tostring(#uniq - 2) .. ")"
    end
    return uniq[1] .. " (+" .. tostring(#uniq - 1) .. ")"
  end

  local joined = uniq[1] .. ", " .. uniq[2]
  if #uniq == 2 then
    return (#joined <= 38) and joined or (uniq[1] .. " (+1)")
  end
  if #joined <= 32 then
    return joined .. " (+" .. tostring(#uniq - 2) .. ")"
  end
  return uniq[1] .. " (+" .. tostring(#uniq - 1) .. ")"
end

local function getUnfinishedObjectiveEffortLabels(task)
  local compiled = task.objectiveArrowLabels or task.objectives
  if not compiled or #compiled == 0 then return nil, false end

  local objs = nil
  if task.questId and C_QuestLog and C_QuestLog.IsOnQuest and C_QuestLog.IsOnQuest(task.questId)
    and C_QuestLog.GetQuestObjectives then
    objs = C_QuestLog.GetQuestObjectives(task.questId)
  end

  local out = {}
  local anyFinished = false
  for i = 1, #compiled do
    local liveObj = objs and objs[i]
    if liveObj and liveObj.finished == true then
      anyFinished = true
    else
      out[#out + 1] = compiled[i]
    end
  end
  if #out == 0 then
    for i = 1, #compiled do
      out[#out + 1] = compiled[i]
    end
  end
  return out, anyFinished
end

local function isSpecificLootTarget(task, wp, lbl)
  if not task or task.type ~= "complete" or not wp then
    return false
  end
  if wp.spots and #wp.spots > 1 then
    return false
  end
  return type(lbl) == "string"
    and (lbl:sub(1, 5) == "Loot " or lbl:sub(1, 8) == "Collect ")
end

local function isPointNpcCompleteTarget(task, wp, lbl)
  if not task or task.type ~= "complete" or not wp then
    return false
  end
  if wp.spots and #wp.spots > 1 then
    return false
  end
  return type(lbl) == "string" and lbl:sub(1, 8) == "Talk to "
end

function ns.FormatArrowTaskLabel(task)
  if not task then return "" end

  if task.type == "accept" and task.itemId and C_Item and C_Item.GetItemCount then
    if (C_Item.GetItemCount(task.itemId) or 0) >= 1 then
      local itemName = extractBracketName(task.label)
      return itemName and ("Use " .. itemName) or "Use quest item"
    end
  end

  if task.type == "complete" and not task.objIndex then
    local objLabels, anyFinished = getUnfinishedObjectiveEffortLabels(task)
    if anyFinished and objLabels and #objLabels > 0 then
      local combined = combineArrowLabels(objLabels)
      if combined ~= "" then
        return combined
      end
    end
  end

  if task.arrowLabel and task.arrowLabel ~= "" then
    return task.arrowLabel
  end

  local t = task.type
  if t == "turnin" and task.npcName and task.npcName ~= "" then
    return "Turn in to " .. task.npcName
  elseif t == "accept" and task.npcName and task.npcName ~= "" then
    return "Talk to " .. task.npcName
  elseif t == "train" and task.npcName and task.npcName ~= "" then
    return "Train at " .. task.npcName
  elseif t == "item" and task.vendorName and task.vendorName ~= "" then
    return "Buy from " .. task.vendorName
  elseif t == "home" and task.npcName and task.npcName ~= "" then
    return "Set hearth at " .. task.npcName
  elseif t == "fp" and task.nodeName and task.nodeName ~= "" then
    return "Get flight path: " .. task.nodeName
  elseif t == "fly" and task.destNode and task.destNode ~= "" then
    return "Fly to " .. task.destNode
  elseif t == "hearth" and task.subzone and task.subzone ~= "" then
    return "Hearth to " .. task.subzone
  elseif t == "complete" and not task.objIndex then
    local objLabels = getUnfinishedObjectiveEffortLabels(task)
    if objLabels and #objLabels > 0 then
      local combined = combineArrowLabels(objLabels)
      if combined ~= "" then
        return combined
      end
    end
  end

  return normalizeEffortLabel(task.label or "")
end

function ns.FormatArrowStepLabel(incomplete)
  if not incomplete or #incomplete == 0 then return "" end
  local labels = {}
  -- Required tasks first, then optional tasks
  for i = 1, #incomplete do
    if not incomplete[i].optional then
      labels[#labels + 1] = ns.FormatArrowTaskLabel(incomplete[i])
    end
  end
  for i = 1, #incomplete do
    if incomplete[i].optional then
      labels[#labels + 1] = ns.FormatArrowTaskLabel(incomplete[i])
    end
  end
  return combineArrowLabels(labels)
end

local function isStaticStepTitle(title)
  return title:sub(1, 9) == "Prep Hub:"
    or title:sub(1, 8) == "Turn-in:"
    or title:sub(1, 4) == "Run "
    or title:sub(1, 10) == "Death-Skip"
    or title:sub(1, 4) == "AH /"
    or title:sub(1, 6) == "Train "
end

function ns.FormatStepTitle(step, guideId)
  if not step then return "" end
  local title = step.title or step.id or ""
  if title:sub(1, 5) == "Hub: " and step.tasks then
    local seen = {}
    local count = 0
    local singleNpc = nil
    for i = 1, #step.tasks do
      local task = step.tasks[i]
      if ns.EvalOnlyIf(task.onlyIf, task) and isNpcQuestTask(task) then
        if not seen[task.npcName] then
          seen[task.npcName] = true
          count = count + 1
          singleNpc = task.npcName
        end
      end
    end
    if count >= 2 then
      return string.format("Quest Hub (%d NPCs)", count)
    elseif count == 1 and singleNpc then
      return "Hub: " .. singleNpc
    end
  end

  if isStaticStepTitle(title) then
    return title
  end

  if step.tasks and #step.tasks > 0 then
    local applicable = {}
    local incomplete = {}
    for i = 1, #step.tasks do
      local task = step.tasks[i]
      if ns.EvalOnlyIf(task.onlyIf, task) then
        applicable[#applicable + 1] = task
        if guideId then
          local done = ns.EvalTask(guideId, step, i, task)
          if not done then
            incomplete[#incomplete + 1] = task
          end
        end
      end
    end
    local pool = (guideId and #incomplete > 0) and incomplete or applicable
    if #pool > 0 then
      local effort = ns.FormatArrowStepLabel(pool)
      if effort and effort ~= "" then
        return effort
      end
    end
  end

  return title
end

local function isDivergentSingleObjective(task, obj)
  if not task or not obj or obj.finished == true or not obj.text or obj.text == "" then
    return false
  end
  -- Unfinished objective reporting N/N (e.g. Classic+ skill-threshold quests reporting 1/1):
  -- numeric status is suppressed, so surface the live objective text instead.
  if obj.numRequired and obj.numRequired > 0 and (obj.numFulfilled or 0) >= obj.numRequired then
    return true
  end
  -- Point-NPC "Talk to <NPC>" task whose live objective text does not mention the NPC at all
  -- (e.g. "Raise your herbalism skill to 20").
  local lbl = task.label or ""
  if lbl:sub(1, 8) == "Talk to " then
    local objLow = obj.text:lower()
    local target = lbl:sub(9):lower()
    local hasToken = false
    for tok in target:gmatch("%a+") do
      if #tok >= 4 then
        hasToken = true
        if objLow:find(tok, 1, true) then
          return false
        end
      end
    end
    if hasToken then
      return true
    end
  end
  return false
end

-- Returns: sublines (table|nil), replacesStatus (bool)
-- For incomplete `complete` tasks, returns per-objective lines from C_QuestLog.GetQuestObjectives
-- (falling back to compiled task.objectives when not yet on the quest or before cache loads).
function ns.GetTaskSublines(task, done, blocked)
  if done or not task or task.type ~= "complete" or task.objIndex then
    return nil, false
  end

  local isGenericLabel = task.label and task.label:sub(1, 10) == "Complete ["
  local compiled = task.objectives

  if not blocked and task.questId and C_QuestLog and C_QuestLog.GetQuestObjectives then
    local objs = C_QuestLog.GetQuestObjectives(task.questId)
    if objs and #objs > 0 and (#objs >= 2 or isGenericLabel or isDivergentSingleObjective(task, objs[1])) then
      local lines = {}
      for i = 1, #objs do
        local o = objs[i]
        local text = o.text
        if (not text or text == "") and compiled and compiled[i] then
          if o.numRequired and o.numRequired > 0 then
            text = string.format("%s: %d/%d", compiled[i], o.numFulfilled or 0, o.numRequired)
          else
            text = compiled[i]
          end
        end
        if text and text ~= "" then
          lines[#lines + 1] = {
            text = text,
            done = o.finished == true,
          }
        end
      end
      if #lines > 0 then
        return lines, true
      end
    end
  end

  if compiled and #compiled > 0 and (#compiled >= 2 or isGenericLabel) then
    local lines = {}
    for i = 1, #compiled do
      if compiled[i] and compiled[i] ~= "" then
        lines[#lines + 1] = {
          text = compiled[i],
          done = false,
        }
      end
    end
    if #lines > 0 then
      return lines, false
    end
  end

  return nil, false
end

-- Returns an ordered list of display groups for a step's applicable tasks:
--   { npcName = string|nil, allDone = bool, items = { { taskIdx, task, done, status, blocked, sublines }, ... } }
-- Accept/turnin tasks with npcName are grouped under their NPC subheader in first-appearance order.
function ns.GroupStepTasks(guideId, step)
  local groups = {}
  local npcGroups = {}
  if not step or not step.tasks then return groups end

  for ti = 1, #step.tasks do
    local task = step.tasks[ti]
    if ns.EvalOnlyIf(task.onlyIf, task) then
      local done, status, blocked = ns.EvalTask(guideId, step, ti, task)
      local sublines, replacesStatus = ns.GetTaskSublines(task, done, blocked)
      if replacesStatus and not blocked then
        status = nil
      end
      local item = {
        taskIdx = ti,
        task = task,
        done = done,
        status = status,
        blocked = blocked,
        sublines = sublines,
      }
      if isNpcQuestTask(task) then
        local g = npcGroups[task.npcName]
        if not g then
          g = { npcName = task.npcName, allDone = true, items = {} }
          npcGroups[task.npcName] = g
          groups[#groups + 1] = g
        end
        g.items[#g.items + 1] = item
        if not done then
          g.allDone = false
        end
      else
        local last = groups[#groups]
        if not last or last.npcName ~= nil then
          last = { npcName = nil, allDone = true, items = {} }
          groups[#groups + 1] = last
        end
        last.items[#last.items + 1] = item
        if not done then
          last.allDone = false
        end
      end
    end
  end

  return groups
end

local function resolveCompleteTaskWaypoint(task, pm, px, py, trace)
  if not task or task.type ~= "complete" or task.objIndex then
    return nil, nil
  end
  local objWps = task.objectiveWaypoints
  if not objWps or #objWps == 0 then
    return nil, nil
  end

  local objs = nil
  if task.questId and C_QuestLog and C_QuestLog.IsOnQuest and C_QuestLog.IsOnQuest(task.questId)
    and C_QuestLog.GetQuestObjectives then
    objs = C_QuestLog.GetQuestObjectives(task.questId)
  end

  local bestWp = nil
  local bestIdx = nil
  local bestDist = math.huge
  local candidates = trace and {} or nil

  for i = 1, #objWps do
    local owp = objWps[i]
    local liveObj = objs and objs[i]
    local isFinished = liveObj and liveObj.finished == true
    if owp and not isFinished then
      local spot = pickNearestSpot(owp, pm, px, py)
      local d = nil
      if pm and px and py then
        d = ns.GetVectorToTarget(pm, px, py, spot.mapId, spot.x, spot.y)
      end
      if d then
        if d < bestDist then
          bestDist = d
          bestWp = owp
          bestIdx = i
        end
      elseif not bestWp then
        bestWp = owp
        bestIdx = i
      end
      if candidates then
        local text = (liveObj and liveObj.text and liveObj.text ~= "" and liveObj.text)
          or (task.objectives and task.objectives[i])
          or ("Objective #" .. tostring(i))
        candidates[#candidates + 1] = {
          index = i,
          text = text,
          waypoint = owp,
          dist = d,
        }
      end
    end
  end

  if not bestWp then
    return nil, nil
  end

  local liveBest = objs and objs[bestIdx]
  local objEffort = (task.objectiveArrowLabels and task.objectiveArrowLabels[bestIdx])
    or (task.objectives and task.objectives[bestIdx])
    or (liveBest and liveBest.text and liveBest.text ~= "" and liveBest.text)
    or ns.FormatArrowTaskLabel(task)
  objEffort = normalizeEffortLabel(objEffort)
  local label = objEffort
  if liveBest and liveBest.numRequired and liveBest.numRequired > 1 then
    label = string.format("%s (%d/%d)", objEffort, liveBest.numFulfilled or 0, liveBest.numRequired)
  end

  if trace then
    trace.objectiveIndex = bestIdx
    trace.objectiveCandidates = candidates
  end
  return bestWp, label
end

local function isHubPointTask(task)
  if not task then return false end
  if task.type == "turnin" or task.type == "train" then
    return true
  end
  if task.type == "accept" and not task.itemId then
    return true
  end
  if task.type == "item" and task.vendorNpcId then
    return true
  end
  if task.type == "complete"
    and not (task.objectiveWaypoints and #task.objectiveWaypoints > 1)
    and isPointNpcCompleteTarget(task, task.waypoint, ns.FormatArrowTaskLabel(task)) then
    return true
  end
  return false
end

-- Filter out tasks that depend on another incomplete task in the same step:
--   1. A `complete` or `turnin` for quest Q waits on any incomplete `accept` task with questId == Q.
--   2. A `turnin` for quest Q waits on any incomplete `complete` or `item` task with questId == Q.
--   3. A task for parent quest P waits on any incomplete helper task with parentQuestId == P.
local function filterReadyTasks(pool)
  if not pool or #pool <= 1 then return pool end
  local blockingAcceptQuests = {}
  local blockingCompleteQuests = {}
  local blockingItemQuests = {}
  local blockingParentQuests = {}
  for i = 1, #pool do
    local t = pool[i]
    if t.type == "accept" and t.questId then
      blockingAcceptQuests[t.questId] = true
    elseif t.type == "complete" and t.questId then
      blockingCompleteQuests[t.questId] = true
    elseif t.type == "item" and t.questId then
      blockingItemQuests[t.questId] = true
    end
    if t.parentQuestId then
      blockingParentQuests[t.parentQuestId] = true
    end
  end
  local ready = {}
  for i = 1, #pool do
    local t = pool[i]
    local blocked = false
    if (t.type == "complete" or t.type == "turnin") and t.questId and blockingAcceptQuests[t.questId] then
      blocked = true
    elseif t.type == "turnin" and t.questId and (blockingCompleteQuests[t.questId] or blockingItemQuests[t.questId]) then
      blocked = true
    elseif not t.parentQuestId and t.questId and blockingParentQuests[t.questId] then
      blocked = true
    end
    if not blocked then
      ready[#ready + 1] = t
    end
  end
  return (#ready > 0) and ready or pool
end

-- Implements Section 3.2 of specs/compiled-guide-spec.md:
-- 2+ incomplete tasks in a merged camp -> step.waypoint (overlap centroid);
-- 2+ incomplete tasks in a hub step -> nearest/first incomplete hub NPC task;
-- 1 incomplete task with task.waypoint -> task.waypoint;
-- else fallback to step.waypoint or first incomplete task's waypoint.
function ns.ResolveArrowTarget(guide, step, trace)
  if not guide or not step then return nil end
  local incomplete = {}
  local incompleteRequired = {}
  for i = 1, #step.tasks do
    local task = step.tasks[i]
    if ns.EvalOnlyIf(task.onlyIf, task) then
      local done = ns.EvalTask(guide.id, step, i, task)
      if not done then
        incomplete[#incomplete + 1] = task
        if not task.optional then
          incompleteRequired[#incompleteRequired + 1] = task
        end
      end
    end
  end

  local ready = filterReadyTasks(incomplete)
  local readyRequired = filterReadyTasks(incompleteRequired)
  local allHubTasks = true
  for i = 1, #ready do
    if not isHubPointTask(ready[i]) then
      allHubTasks = false
      break
    end
  end

  local pm, px, py = ns.GetPlayerPos()
  local chosen = nil
  local label = ns.FormatStepTitle(step)
  local selectedTask = nil
  local isArea = false
  local useItem = false
  local keepDistance = false

  if trace then
    trace.incompleteCount = #incomplete
    trace.incompleteRequiredCount = #incompleteRequired
    trace.allHubTasks = allHubTasks
  end

  if #ready == 1 and (ready[1].waypoint or ready[1].objectiveWaypoints) then
    selectedTask = ready[1]
    local objWp, objLabel = resolveCompleteTaskWaypoint(ready[1], pm, px, py, trace)
    if objWp then
      chosen = objWp
      label = objLabel
      keepDistance = isSpecificLootTarget(ready[1], objWp, objLabel)
      isArea = not keepDistance and not isPointNpcCompleteTarget(ready[1], objWp, objLabel)
      if trace then
        trace.branch = "single_incomplete_task_objective"
        trace.selectedTask = ready[1]
      end
    else
      chosen = ready[1].waypoint
      label = ns.FormatArrowTaskLabel(ready[1])
      if selectedTask.type == "accept" and selectedTask.itemId
        and C_Item and C_Item.GetItemCount and (C_Item.GetItemCount(selectedTask.itemId) or 0) >= 1 then
        useItem = true
      elseif selectedTask.type == "complete" then
        keepDistance = isSpecificLootTarget(selectedTask, chosen, label)
        isArea = not keepDistance and not isPointNpcCompleteTarget(selectedTask, chosen, label)
      elseif selectedTask.type == "item" and not selectedTask.vendorNpcId then
        if selectedTask.objectId and not (chosen and chosen.spots and #chosen.spots > 1) then
          keepDistance = true
        else
          isArea = true
        end
      elseif selectedTask.type == "accept" and selectedTask.itemId then
        isArea = true
      end
      if trace then
        trace.branch = "single_incomplete_task"
        trace.selectedTask = ready[1]
      end
    end
  elseif #ready >= 2 and allHubTasks then
    local pool = (#readyRequired > 0) and readyRequired or ready
    local bestTask = nil
    local bestDist = math.huge
    local candidates = trace and {} or nil
    for i = 1, #pool do
      local t = pool[i]
      if t.waypoint then
        local d = nil
        if pm == t.waypoint.mapId and px and py then
          d = ns.DistanceYards(pm, px, py, t.waypoint.x, t.waypoint.y)
          if d < bestDist then
            bestDist = d
            bestTask = t
          end
        elseif not bestTask then
          bestTask = t
        end
        if candidates then
          candidates[#candidates + 1] = { task = t, dist = d }
        end
      end
    end
    if bestTask then
      chosen = bestTask.waypoint
      label = ns.FormatArrowTaskLabel(bestTask)
      selectedTask = bestTask
      if trace then
        trace.branch = "hub_nearest_npc"
        trace.selectedTask = bestTask
        trace.candidates = candidates
      end
    else
      chosen = step.waypoint
      selectedTask = ready[1]
      if ready[1] then label = ns.FormatArrowTaskLabel(ready[1]) end
      if trace then
        trace.branch = "hub_fallback_step_waypoint"
        trace.candidates = candidates
      end
    end
  elseif #ready >= 2 and step.waypoint then
    local hasMultiObjOrSpecific = false
    for i = 1, #ready do
      local t = ready[i]
      if t.type == "complete" and not t.objIndex and t.objectiveWaypoints and #t.objectiveWaypoints > 0 then
        hasMultiObjOrSpecific = true
        break
      end
      if t.waypoint and (
        isSpecificLootTarget(t, t.waypoint, ns.FormatArrowTaskLabel(t))
        or isPointNpcCompleteTarget(t, t.waypoint, ns.FormatArrowTaskLabel(t))
      ) then
        hasMultiObjOrSpecific = true
        break
      end
    end

    local resolvedMerged = false
    if hasMultiObjOrSpecific then
      local pool = (#readyRequired > 0) and readyRequired or ready
      local bestCand = nil
      local bestDist = math.huge
      local candidates = trace and {} or nil
      for i = 1, #pool do
        local t = pool[i]
        local subTrace = trace and {} or nil
        local candWp, candLabel = resolveCompleteTaskWaypoint(t, pm, px, py, subTrace)
        if not candWp then
          candWp = t.waypoint
          candLabel = ns.FormatArrowTaskLabel(t)
        end
        if candWp then
          local spot = pickNearestSpot(candWp, pm, px, py)
          local d = nil
          if pm and px and py then
            d = ns.GetVectorToTarget(pm, px, py, spot.mapId, spot.x, spot.y)
          end
          local cand = {
            task = t,
            wp = candWp,
            label = candLabel,
            dist = d,
            objIdx = subTrace and subTrace.objectiveIndex or nil,
            objCandidates = subTrace and subTrace.objectiveCandidates or nil,
          }
          if candidates then
            candidates[#candidates + 1] = cand
          end
          if d then
            if d < bestDist then
              bestDist = d
              bestCand = cand
            end
          elseif not bestCand then
            bestCand = cand
          end
        end
      end

      if bestCand then
        resolvedMerged = true
        chosen = bestCand.wp
        selectedTask = bestCand.task
        if selectedTask.type == "accept" and selectedTask.itemId
          and C_Item and C_Item.GetItemCount and (C_Item.GetItemCount(selectedTask.itemId) or 0) >= 1 then
          useItem = true
        elseif selectedTask.type == "complete" then
          keepDistance = isSpecificLootTarget(selectedTask, chosen, bestCand.label)
          isArea = not keepDistance and not isPointNpcCompleteTarget(selectedTask, chosen, bestCand.label)
        elseif selectedTask.type == "accept" and selectedTask.itemId then
          isArea = true
        end
        label = bestCand.label or ns.FormatArrowTaskLabel(selectedTask)
        if #ready > 1 and not useItem then
          label = string.format("%s (+%d)", label, #ready - 1)
        end
        if trace then
          trace.branch = "merged_camp_nearest_objective"
          trace.selectedTask = selectedTask
          trace.candidates = candidates
          trace.objectiveIndex = bestCand.objIdx
          trace.objectiveCandidates = bestCand.objCandidates
        end
      end
    end

    if not resolvedMerged then
      chosen = step.waypoint
      isArea = true
      local stepEffort = ns.FormatArrowStepLabel(ready)
      if stepEffort:find(" %(+", 1, false) then
        local spot = pickNearestSpot(chosen, pm, px, py)
        local ordered = {}
        for i = 1, #ready do
          local t = ready[i]
          local td = math.huge
          if t.waypoint and spot and spot.mapId == t.waypoint.mapId then
            local tsp = pickNearestSpot(t.waypoint, spot.mapId, spot.x, spot.y)
            td = ns.DistanceYards(spot.mapId, spot.x, spot.y, tsp.x, tsp.y)
          end
          ordered[i] = { task = t, dist = td, idx = i }
        end
        table.sort(ordered, function(a, b)
          if a.dist ~= b.dist then return a.dist < b.dist end
          return a.idx < b.idx
        end)
        local sortedTasks = {}
        for i = 1, #ordered do sortedTasks[i] = ordered[i].task end
        local alignedEffort = ns.FormatArrowStepLabel(sortedTasks)
        if alignedEffort ~= "" then
          stepEffort = alignedEffort
        end
      end
      if stepEffort ~= "" then
        label = stepEffort
      end
      if trace then
        trace.branch = "merged_camp_step_waypoint"
      end
    end
  else
    chosen = step.waypoint or (ready[1] and ready[1].waypoint)
    selectedTask = ready[1]
    if ready[1] then
      label = ns.FormatArrowTaskLabel(ready[1])
      if selectedTask.type == "accept" and selectedTask.itemId
        and C_Item and C_Item.GetItemCount and (C_Item.GetItemCount(selectedTask.itemId) or 0) >= 1 then
        useItem = true
      elseif selectedTask.type == "complete" then
        keepDistance = isSpecificLootTarget(selectedTask, chosen, label)
        isArea = not keepDistance and not isPointNpcCompleteTarget(selectedTask, chosen, label)
      elseif selectedTask.type == "accept" and selectedTask.itemId then
        isArea = true
      end
    end
    if trace then
      trace.branch = step.waypoint and "fallback_step_waypoint" or "fallback_first_incomplete_task"
      trace.selectedTask = ready[1]
    end
  end

  if not chosen then
    if trace then trace.branch = (trace.branch or "none") .. " (no_waypoint)" end
    return nil
  end
  if not useItem and not keepDistance and chosen.spots and #chosen.spots > 1 then
    isArea = true
  end
  local target = pickNearestSpot(chosen, pm, px, py, trace)
  target.label = label
  target.task = selectedTask
  target.isArea = isArea
  target.useItem = useItem
  target.keepDistance = keepDistance
  return target
end

ns._transitionNoteState = {
  guideId = nil,
  step = nil,
  announced = {},
}

function ns.ResetStepTransitionNoteState()
  ns._transitionNoteState = {
    guideId = nil,
    step = nil,
    announced = {},
  }
  ns._lastSkippedStepKey = nil
end

-- Tracks active step changes within a guide and returns a carry-forward note string
-- when a step with `noteOnComplete = true` completes naturally and advances.
function ns.ConsumeStepTransitionNote(guide, activeStep)
  local st = ns._transitionNoteState
  if not guide or not guide.id then
    st.guideId = nil
    st.step = nil
    return nil
  end

  local prevGuideId = st.guideId
  local prevStep = st.step
  st.guideId = guide.id
  st.step = activeStep

  if not prevStep or prevGuideId ~= guide.id then
    return nil
  end
  if activeStep and activeStep.id == prevStep.id then
    return nil
  end

  local key = guide.id .. ":" .. tostring(prevStep.id)
  if ns._lastSkippedStepKey == key then
    ns._lastSkippedStepKey = nil
    return nil
  end

  if prevStep.noteOnComplete
    and type(prevStep.note) == "string"
    and prevStep.note ~= ""
    and not st.announced[key]
    and ns.IsStepComplete(guide.id, prevStep) then
    st.announced[key] = true
    return prevStep.note
  end
  return nil
end
