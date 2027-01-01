-- Telemetry.lua: Empirical calibration & trajectory recorder (Interface 16001).
-- Writes account-wide SavedVariables (`ForeverGuideTelemetryDB`) for offline
-- heuristic calibration and future directed route synthesis.
local _, ns = ...

local SCHEMA_VERSION = 1

-- Adaptive trajectory sampling thresholds
local POLL_INTERVAL_SEC = 0.5
local DIST_THRESHOLD_YDS = 20.0
local TURN_MIN_DIST_YDS = 6.0
local TURN_ANGLE_RAD = 0.66       -- ~38 degrees
local HEARTBEAT_SEC = 5.0
local HEARTBEAT_MIN_DIST_YDS = 4.0
local IDLE_THRESHOLD_SEC = 25.0
local GAP_BREAK_SEC = 12.0
local TELEPORT_MIN_YDS = 50.0
local TELEPORT_SPEED_MULT = 2.5

-- Track point flag bitmask (packed as integer for compact SavedVariables)
local FLAG_FALLING = 1
local FLAG_INDOORS = 2
local FLAG_SWIMMING = 4
local FLAG_COMBAT = 8
local FLAG_GHOST = 16
local FLAG_MOUNTED = 32
local FLAG_STATE_FLIP = 64
local FLAG_TURN = 128

-- State-flip mask: terrain/mode transitions that define exact obstacle boundaries
local TERRAIN_MASK = FLAG_FALLING + FLAG_INDOORS + FLAG_SWIMMING + FLAG_GHOST

local REZ_SICKNESS_SPELL_ID = 15007

local function getNow()
  return (GetTime and GetTime()) or 0
end

local function getEpoch()
  return (time and time()) or 0
end

local function round1(v)
  return math.floor(v * 10 + 0.5) / 10
end

local function round2(v)
  return math.floor(v * 100 + 0.5) / 100
end

local function round4(v)
  return math.floor(v * 10000 + 0.5) / 10000
end

local function isSecret(v)
  return v ~= nil and issecretvalue ~= nil and issecretvalue(v) == true
end

local function safeBool(fn, ...)
  if not fn then return false end
  local ok, res = pcall(fn, ...)
  if not ok or isSecret(res) then return false end
  return res and true or false
end

local function safeNum(fn, ...)
  if not fn then return nil end
  local ok, res = pcall(fn, ...)
  if not ok or isSecret(res) or type(res) ~= "number" then return nil end
  return res
end

local function safeStr(fn, ...)
  if not fn then return "" end
  local ok, res = pcall(fn, ...)
  if not ok or isSecret(res) or type(res) ~= "string" then return "" end
  return res
end

local function extractCreatureNpcId(guid)
  if isSecret(guid) or type(guid) ~= "string" then return nil end
  local idStr = guid:match("^Creature%-%d+%-%d+%-%d+%-%d+%-(%d+)%-")
  return idStr and tonumber(idStr) or nil
end

local function getNpcId(unit)
  if not UnitGUID then return nil end
  local ok, guid = pcall(UnitGUID, unit)
  if not ok then return nil end
  return extractCreatureNpcId(guid)
end

local function getSubZone()
  local sz = safeStr(GetSubZoneText)
  if sz == "" then
    sz = safeStr(GetRealZoneText)
  end
  return sz
end

local function hasRezSickness()
  if C_UnitAuras and C_UnitAuras.GetPlayerAuraBySpellID then
    local ok, aura = pcall(C_UnitAuras.GetPlayerAuraBySpellID, REZ_SICKNESS_SPELL_ID)
    if ok and not isSecret(aura) and aura then return true end
  end
  if UnitDebuff then
    for i = 1, 40 do
      local ok, name, _, _, _, _, _, _, _, _, spellId = pcall(UnitDebuff, "player", i)
      if not ok or isSecret(name) or not name then break end
      if (not isSecret(spellId) and spellId == REZ_SICKNESS_SPELL_ID) or name == "Resurrection Sickness" then
        return true
      end
    end
  end
  return false
end

local tmpVec = CreateVector2D and CreateVector2D(0, 0) or { x = 0, y = 0 }
local tmpCorner0 = CreateVector2D and CreateVector2D(0, 0) or { x = 0, y = 0 }
local tmpCorner1 = CreateVector2D and CreateVector2D(1, 1) or { x = 1, y = 1 }

local function safePlayerPos()
  local pm, px, py = ns.GetPlayerPos()
  if isSecret(pm) or isSecret(px) or isSecret(py) then
    return nil, nil, nil
  end
  return pm, px, py
end

local function getWorldPos(mapId, x, y)
  if not mapId or not x or not y then return nil, nil, nil end
  if isSecret(mapId) or isSecret(x) or isSecret(y) then return nil, nil, nil end
  if C_Map and C_Map.GetWorldPosFromMapPos then
    tmpVec.x, tmpVec.y = x, y
    local ok, cont, wp = pcall(C_Map.GetWorldPosFromMapPos, mapId, tmpVec)
    if ok and not isSecret(cont) and not isSecret(wp) and cont and wp
      and not isSecret(wp.x) and not isSecret(wp.y) and wp.x and wp.y then
      return cont, wp.x, wp.y
    end
  end
  return nil, nil, nil
end

local function worldDist(c1, wx1, wy1, c2, wx2, wy2, m1, x1, y1, m2, x2, y2)
  if c1 and c2 and c1 == c2 and wx1 and wy1 and wx2 and wy2 then
    local dx = wx2 - wx1
    local dy = wy2 - wy1
    return math.sqrt(dx * dx + dy * dy)
  end
  if m1 and m2 and m1 == m2 and x1 and y1 and x2 and y2 then
    return ns.DistanceYards(m1, x1, y1, x2, y2)
  end
  return nil
end

local function angleDiff(a, b)
  local d = (b - a + math.pi) % (2 * math.pi) - math.pi
  return math.abs(d)
end

local function classifyStepKind(step)
  if not step then return "other" end
  local title = step.title or ""
  if title:sub(1, 10) == "Death-Skip" or title:sub(1, 10) == "Death Skip" then
    return "death_skip"
  end
  if title:sub(1, 9) == "Travel to" then
    return "travel"
  end
  local tasks = step.tasks or {}
  local completeCount = 0
  local hasHub = false
  local hasCamp = false
  for i = 1, #tasks do
    local t = tasks[i]
    if t.type == "complete" then
      hasCamp = true
      completeCount = completeCount + 1
    elseif t.type == "accept" and t.itemId then
      hasCamp = true
      completeCount = completeCount + 1
    elseif t.type == "accept" or t.type == "turnin" or t.type == "train" or (t.type == "item" and t.vendorNpcId) then
      hasHub = true
    end
  end
  if hasCamp and not hasHub then
    return (completeCount >= 2) and "merged_camp" or "camp"
  end
  if hasHub then
    return "hub"
  end
  return "other"
end

local function summarizeStepTasks(step)
  local counts = {
    accept = 0,
    turnin = 0,
    complete = 0,
    vendor = 0,
    train = 0,
    other = 0,
    distinctNpcs = 0,
    questIds = {},
  }
  local seenNpc = {}
  local seenQ = {}
  local tasks = (step and step.tasks) or {}
  for i = 1, #tasks do
    local t = tasks[i]
    if ns.EvalOnlyIf(t.onlyIf, t) then
      if t.type == "accept" then
        counts.accept = counts.accept + 1
      elseif t.type == "turnin" then
        counts.turnin = counts.turnin + 1
      elseif t.type == "complete" then
        counts.complete = counts.complete + 1
      elseif t.type == "item" and t.vendorNpcId then
        counts.vendor = counts.vendor + 1
      elseif t.type == "train" then
        counts.train = counts.train + 1
      else
        counts.other = counts.other + 1
      end
      local npcKey = t.npcId or t.vendorNpcId or t.npcName or t.vendorName
      if npcKey and not seenNpc[npcKey] then
        seenNpc[npcKey] = true
        counts.distinctNpcs = counts.distinctNpcs + 1
      end
      if t.questId and not seenQ[t.questId] then
        seenQ[t.questId] = true
        counts.questIds[#counts.questIds + 1] = t.questId
      end
    end
  end
  return counts
end

local function findStepIndex(guide, step)
  if not guide or not guide.steps or not step then return nil end
  for i = 1, #guide.steps do
    if guide.steps[i] == step or guide.steps[i].id == step.id then
      return i
    end
  end
  return nil
end

local function getQuestTimeLimit(questId)
  if not questId then return nil end
  if C_QuestLog and C_QuestLog.GetTimeAllowed then
    local totalTime = safeNum(C_QuestLog.GetTimeAllowed, questId)
    if totalTime and totalTime > 0 then
      return math.floor(totalTime + 0.5)
    end
  end
  return nil
end

local function getMovementFlags()
  local flags = 0
  if safeBool(IsFalling) then flags = flags + FLAG_FALLING end
  if safeBool(IsIndoors) then flags = flags + FLAG_INDOORS end
  if safeBool(IsSwimming) then flags = flags + FLAG_SWIMMING end
  if safeBool(UnitAffectingCombat, "player") then flags = flags + FLAG_COMBAT end
  if safeBool(UnitIsGhost, "player") then flags = flags + FLAG_GHOST end
  if safeBool(IsMounted) then flags = flags + FLAG_MOUNTED end
  return flags
end

local function bitAnd(a, b)
  -- Pure Lua 5.1 bitwise AND (no bit32 dependency)
  local res = 0
  local bitVal = 1
  while a > 0 and b > 0 do
    local ra = a % 2
    local rb = b % 2
    if ra == 1 and rb == 1 then
      res = res + bitVal
    end
    a = (a - ra) / 2
    b = (b - rb) / 2
    bitVal = bitVal * 2
  end
  return res
end

local function packTrackPoint(relT, x, y, wx, wy, spd, flags)
  local xi = math.floor(x * 10000 + 0.5)
  local yi = math.floor(y * 10000 + 0.5)
  local wxs = wx and string.format("%.1f", wx) or ""
  local wys = wy and string.format("%.1f", wy) or ""
  return string.format("%.1f,%d,%d,%s,%s,%.1f,%d", relT, xi, yi, wxs, wys, spd or 0, flags or 0)
end

-- Module runtime state (ephemeral, never serialized directly)
local runtime = {
  session = nil,
  t0 = 0,
  activeStep = nil,       -- live step summary table being populated
  activeStepRef = nil,    -- guide step table reference
  activeStepQuestSet = {},
  activeArrowTarget = nil,
  lastActiveTs = 0,
  lastPollTs = 0,
  -- Track segment state
  curTrack = nil,
  lastRec = nil,          -- { t, m, x, y, c, wx, wy, spd, flags, heading }
  lastPoll = nil,         -- { t, m, x, y, c, wx, wy, spd, flags }
  -- Taxi / zone transit state
  onTaxi = false,
  taxiStart = nil,
  lastZone = nil,         -- { t, m, x, y, c, wx, wy, sz }
  -- Combat state
  curCombat = nil,
  -- Death state
  curDeath = nil,
  -- Objective progress cache for detecting obj ticks: objCache[questId][objIdx] = numFulfilled
  objCache = {},
}

function ns.InitTelemetryDB()
  if type(ForeverGuideTelemetryDB) ~= "table" then
    ForeverGuideTelemetryDB = {}
  end
  local tdb = ForeverGuideTelemetryDB
  tdb.schemaVersion = SCHEMA_VERSION
  if tdb.enabled == nil then
    tdb.enabled = true
  end
  tdb.mapMeta = tdb.mapMeta or {}
  tdb.questMeta = tdb.questMeta or {}
  tdb.sessions = tdb.sessions or {}
  return tdb
end

function ns.IsTelemetryEnabled()
  local tdb = ns.InitTelemetryDB()
  return tdb.enabled ~= false
end

function ns.SetTelemetryEnabled(val)
  local tdb = ns.InitTelemetryDB()
  tdb.enabled = val and true or false
  if not tdb.enabled then
    runtime.curTrack = nil
    runtime.lastRec = nil
  end
  return tdb.enabled
end

function ns.ClearTelemetryDB()
  ForeverGuideTelemetryDB = {
    schemaVersion = SCHEMA_VERSION,
    enabled = true,
    mapMeta = {},
    questMeta = {},
    sessions = {},
  }
  runtime.session = nil
  runtime.activeStep = nil
  runtime.activeStepRef = nil
  runtime.activeStepQuestSet = {}
  runtime.curTrack = nil
  runtime.lastRec = nil
  runtime.lastPoll = nil
  runtime.curCombat = nil
  runtime.curDeath = nil
  runtime.objCache = {}
end

local function relTime(now)
  return round2(math.max(0, (now or getNow()) - runtime.t0))
end

local function recordMapMeta(mapId)
  if not mapId or mapId <= 0 then return end
  local tdb = ns.InitTelemetryDB()
  if tdb.mapMeta[mapId] then return end
  local entry = { mapId = mapId }
  if C_Map and C_Map.GetMapInfo then
    local ok, info = pcall(C_Map.GetMapInfo, mapId)
    if ok and info and info.name then
      entry.name = info.name
    end
  end
  if C_Map and C_Map.GetMapWorldSize then
    local ok, w, h = pcall(C_Map.GetMapWorldSize, mapId)
    if ok and w and w > 0 and h and h > 0 then
      entry.worldW = round1(w)
      entry.worldH = round1(h)
    end
  end
  if C_Map and C_Map.GetWorldPosFromMapPos then
    tmpCorner0.x, tmpCorner0.y = 0, 0
    tmpCorner1.x, tmpCorner1.y = 1, 1
    local ok0, c0, w0 = pcall(C_Map.GetWorldPosFromMapPos, mapId, tmpCorner0)
    local ok1, c1, w1 = pcall(C_Map.GetWorldPosFromMapPos, mapId, tmpCorner1)
    if ok0 and ok1 and c0 and c0 == c1 and w0 and w1 and w0.x and w0.y and w1.x and w1.y then
      entry.cont = c0
      entry.w00x = round1(w0.x)
      entry.w00y = round1(w0.y)
      entry.w11x = round1(w1.x)
      entry.w11y = round1(w1.y)
      if not entry.worldW then
        entry.worldW = round1(math.abs(w0.y - w1.y))
        entry.worldH = round1(math.abs(w0.x - w1.x))
      end
    end
  end
  tdb.mapMeta[mapId] = entry
end

local function ensureSession(guide)
  if not ns.IsTelemetryEnabled() then return nil end
  local g = guide or (ns.GetActiveGuide and ns.GetActiveGuide())
  local guideId = g and g.id or nil

  if runtime.session and (not guideId or runtime.session.guideId == guideId) then
    runtime.session.endedAt = getEpoch()
    return runtime.session
  end

  if runtime.session then
    if runtime.activeStep then
      finishActiveStep(getNow(), false, true)
    end
    runtime.session.endedAt = getEpoch()
  end

  local tdb = ns.InitTelemetryDB()
  local now = getNow()
  local epoch = getEpoch()
  local ctx = ns.GetPlayerContext()
  local db = ns.InitDB()

  local gameBuild, toc = "unknown", nil
  if GetBuildInfo then
    local v, b, _, t = GetBuildInfo()
    if v then
      gameBuild = tostring(v) .. (b and ("." .. tostring(b)) or "")
    end
    toc = t
  end

  local sess = {
    id = string.format("%d-%d", epoch, #tdb.sessions + 1),
    startedAt = epoch,
    endedAt = epoch,
    gameBuild = gameBuild,
    interfaceVersion = toc,
    guideId = guideId,
    guideMeta = g and g.meta and {
      compiledAt = g.meta.compiledAt,
      questieDbCommit = g.meta.questieDbCommit,
    } or nil,
    player = {
      race = ctx.race,
      class = ctx.class,
      faction = ctx.faction,
      startLevel = ctx.level,
      startXp = safeNum(UnitXP, "player") or 0,
      xpMax = safeNum(UnitXPMax, "player") or 0,
      autoAccept = db.autoAccept == true,
      autoTurnin = db.autoTurnin == true,
    },
    steps = {},
    quests = {},
    combats = {},
    deaths = {},
    transits = {},
    tracks = {},
  }

  tdb.sessions[#tdb.sessions + 1] = sess
  runtime.session = sess
  runtime.t0 = now
  runtime.lastActiveTs = now
  runtime.lastPollTs = now
  runtime.activeStep = nil
  runtime.activeStepRef = nil
  runtime.activeStepQuestSet = {}
  runtime.curTrack = nil
  runtime.lastRec = nil
  runtime.lastPoll = nil
  return sess
end

local function closeTrackSegment()
  runtime.curTrack = nil
  runtime.lastRec = nil
end

local function openTrackSegment(sess, mapId, cont, reason)
  local seg = {
    m = mapId,
    c = cont,
    stepId = runtime.activeStep and runtime.activeStep.stepId or nil,
    reason = reason or "start",
    pts = {},
  }
  sess.tracks[#sess.tracks + 1] = seg
  runtime.curTrack = seg
  runtime.lastRec = nil
  return seg
end

local function appendTrackPoint(sess, now, m, x, y, c, wx, wy, spd, flags, heading, reason)
  if not m or not x or not y then return end
  if not runtime.curTrack or runtime.curTrack.m ~= m then
    openTrackSegment(sess, m, c, reason or "map")
  end
  local pt = packTrackPoint(relTime(now), x, y, wx, wy, spd, flags)
  local pts = runtime.curTrack.pts
  pts[#pts + 1] = pt
  runtime.lastRec = {
    t = now,
    m = m,
    x = x,
    y = y,
    c = c,
    wx = wx,
    wy = wy,
    spd = spd or 0,
    flags = flags or 0,
    heading = heading,
  }
end

local function currentArrowDist(pm, px, py)
  local tgt = runtime.activeArrowTarget
  if not tgt or not pm or not px or not py then return nil end
  local d = ns.GetVectorToTarget(pm, px, py, tgt.mapId, tgt.x, tgt.y)
  return d and math.floor(d + 0.5) or nil
end

local function markStepArrived(now)
  local st = runtime.activeStep
  if not st or st.arrivedTs ~= nil then return end
  st.arrivedTs = relTime(now)
  st.travelSec = round2(math.max(0, st.arrivedTs - st.startTs - (st._travelIdleSec or 0)))
end

local function finishActiveStep(now, manualSkipped, partial)
  local st = runtime.activeStep
  if not st then return end
  local endRel = relTime(now)
  st.endTs = endRel
  if st.arrivedTs == nil then
    st.travelSec = round2(math.max(0, endRel - st.startTs - (st._travelIdleSec or 0)))
    st.workSec = 0
  else
    st.workSec = round2(math.max(0, endRel - st.arrivedTs - (st._workIdleSec or 0)))
  end
  st.idleSec = round2((st._travelIdleSec or 0) + (st._workIdleSec or 0))
  st._travelIdleSec = nil
  st._workIdleSec = nil
  st.travelPathYds = round1(st.travelPathYds or 0)
  st.travelCombatSec = round2(st.travelCombatSec or 0)
  st.combatSec = round2(st.combatSec or 0)
  if st._speedSamples and st._speedSamples > 0 then
    st.avgMoveSpeed = round2(st._speedSum / st._speedSamples)
  end
  st._speedSamples = nil
  st._speedSum = nil
  if manualSkipped then
    st.manualSkipped = true
  end
  if partial then
    st.partial = true
  end
  st.endLevel = safeNum(UnitLevel, "player") or st.startLevel
  st.endXp = safeNum(UnitXP, "player") or 0
  st.endXpMax = safeNum(UnitXPMax, "player") or 0
  st.endRested = safeNum(GetXPExhaustion) or 0
  if safeBool(IsInGroup) then
    st.inGroup = true
  end
  runtime.activeStep = nil
  runtime.activeStepRef = nil
  runtime.activeStepQuestSet = {}
end

local function startActiveStep(sess, guide, step, arrowTarget, now)
  local pm, px, py = safePlayerPos()
  if pm then recordMapMeta(pm) end
  local db = ns.InitDB()
  local counts = summarizeStepTasks(step)
  local kind = classifyStepKind(step)
  local startRel = relTime(now)

  local wp = (arrowTarget and arrowTarget.mapId and arrowTarget) or step.waypoint
  local euclid = nil
  if wp and pm and px and py then
    local d = ns.GetVectorToTarget(pm, px, py, wp.mapId, wp.x, wp.y)
    if d then euclid = round1(d) end
  end

  local st = {
    stepId = step.id,
    stepIdx = findStepIndex(guide, step),
    kind = kind,
    title = step.title,
    wp = wp and { mapId = wp.mapId, x = round4(wp.x), y = round4(wp.y) } or nil,
    startTs = startRel,
    arrivedTs = nil,
    endTs = nil,
    travelSec = 0,
    workSec = 0,
    idleSec = 0,
    travelEuclidYds = euclid,
    travelPathYds = 0,
    travelCombatSec = 0,
    avgMoveSpeed = nil,
    combatSec = 0,
    kills = 0,
    deaths = 0,
    manualSkipped = false,
    manualTasks = 0,
    taskCounts = counts,
    startLevel = safeNum(UnitLevel, "player") or 1,
    startXp = safeNum(UnitXP, "player") or 0,
    startXpMax = safeNum(UnitXPMax, "player") or 0,
    startRested = safeNum(GetXPExhaustion) or 0,
    endLevel = nil,
    endXp = nil,
    endXpMax = nil,
    endRested = nil,
    questXpAwarded = 0,
    inGroup = safeBool(IsInGroup),
    autoAccept = db.autoAccept == true,
    autoTurnin = db.autoTurnin == true,
    _travelIdleSec = 0,
    _workIdleSec = 0,
    _speedSum = 0,
    _speedSamples = 0,
  }

  local arriveRadius = (kind == "camp" or kind == "merged_camp") and 45 or ((wp and wp.radius) or 20)
  if euclid and euclid <= arriveRadius then
    st.arrivedTs = startRel
    st.travelSec = 0
  end

  sess.steps[#sess.steps + 1] = st
  runtime.activeStep = st
  runtime.activeStepRef = step
  runtime.activeStepQuestSet = {}
  for i = 1, #counts.questIds do
    runtime.activeStepQuestSet[counts.questIds[i]] = true
  end
  runtime.activeArrowTarget = arrowTarget
end

-- Called from UI.lua RefreshUI whenever visible step / arrow target updates
function ns.TelemetrySyncActiveStep(guide, activeStep, arrowTarget)
  if not ns.IsTelemetryEnabled() then return end
  local now = getNow()
  if not guide then return end
  local sess = ensureSession(guide)
  if not sess then return end

  runtime.activeArrowTarget = arrowTarget
  if activeStep == nil then
    if runtime.activeStep then
      finishActiveStep(now, false)
    end
    return
  end

  if runtime.activeStep and runtime.activeStep.stepId == activeStep.id then
    if safeBool(IsInGroup) then
      runtime.activeStep.inGroup = true
    end
    return
  end

  if runtime.activeStep then
    finishActiveStep(now, false)
  end
  startActiveStep(sess, guide, activeStep, arrowTarget, now)
end

function ns.TelemetryOnManualAction(actionKind, guideId, stepId, taskIdx)
  if not ns.IsTelemetryEnabled() then return end
  local now = getNow()
  runtime.lastActiveTs = now
  local st = runtime.activeStep
  if not st or st.stepId ~= stepId then return end
  if actionKind == "skip" then
    st.manualSkipped = true
  elseif actionKind == "toggle" then
    st.manualTasks = (st.manualTasks or 0) + 1
  end
end

local function logQuestEvent(ev, data)
  if not ns.IsTelemetryEnabled() then return end
  local sess = ensureSession()
  if not sess then return end
  local now = getNow()
  runtime.lastActiveTs = now

  local pm, px, py = safePlayerPos()
  if pm then recordMapMeta(pm) end
  local rec = {
    t = relTime(now),
    ev = ev,
    stepId = runtime.activeStep and runtime.activeStep.stepId or nil,
    m = pm,
    x = px and round4(px) or nil,
    y = py and round4(py) or nil,
    sz = getSubZone(),
    ad = currentArrowDist(pm, px, py),
  }
  if data then
    for k, v in pairs(data) do
      rec[k] = v
    end
  end
  sess.quests[#sess.quests + 1] = rec

  if rec.q and runtime.activeStepQuestSet[rec.q] then
    markStepArrived(now)
  end
end

function ns.TelemetryOnQuestAccepted(arg1, arg2)
  if not ns.IsTelemetryEnabled() then return end
  if isSecret(arg1) or isSecret(arg2) then return end
  local questId = (type(arg2) == "number" and arg2) or arg1
  if type(questId) ~= "number" or questId <= 0 then return end
  local timeLimit = getQuestTimeLimit(questId)
  local tdb = ns.InitTelemetryDB()
  if timeLimit then
    local qm = tdb.questMeta[questId] or {}
    qm.limitSec = timeLimit
    tdb.questMeta[questId] = qm
  end
  logQuestEvent("accept", {
    q = questId,
    tl = timeLimit,
    npc = getNpcId("npc"),
  })
end

function ns.TelemetryOnQuestTurnedIn(questId, xpReward, moneyReward)
  if not ns.IsTelemetryEnabled() then return end
  if isSecret(questId) or type(questId) ~= "number" or questId <= 0 then return end
  local xp = (not isSecret(xpReward) and type(xpReward) == "number") and xpReward or nil
  local tdb = ns.InitTelemetryDB()
  if xp and xp > 0 then
    local qm = tdb.questMeta[questId] or {}
    qm.xpReward = xp
    qm.seenLevel = safeNum(UnitLevel, "player") or qm.seenLevel
    tdb.questMeta[questId] = qm
    if runtime.activeStep then
      runtime.activeStep.questXpAwarded = (runtime.activeStep.questXpAwarded or 0) + xp
    end
  end
  runtime.objCache[questId] = nil
  logQuestEvent("turnin", {
    q = questId,
    xp = xp,
    npc = getNpcId("npc"),
  })
end

function ns.TelemetryOnQuestLogUpdate()
  if not ns.IsTelemetryEnabled() then return end
  if not C_QuestLog or not C_QuestLog.GetQuestObjectives then return end
  local st = runtime.activeStep
  if not st or not st.taskCounts or not st.taskCounts.questIds then return end
  local qids = st.taskCounts.questIds
  for i = 1, #qids do
    local qid = qids[i]
    if C_QuestLog.IsOnQuest and C_QuestLog.IsOnQuest(qid) then
      local objs = C_QuestLog.GetQuestObjectives(qid)
      if objs then
        local cache = runtime.objCache[qid]
        if not cache then
          cache = {}
          runtime.objCache[qid] = cache
          -- Seed initial progress without emitting spurious ticks
          for oi = 1, #objs do
            cache[oi] = (objs[oi].numFulfilled or 0)
          end
        else
          for oi = 1, #objs do
            local o = objs[oi]
            local cur = o.numFulfilled or 0
            local prev = cache[oi] or 0
            if cur > prev then
              cache[oi] = cur
              logQuestEvent("obj", {
                q = qid,
                oi = oi,
                cur = cur,
                req = o.numRequired or 0,
              })
            end
          end
        end
      end
    end
  end
end

function ns.TelemetryOnNpcService(kind)
  if not ns.IsTelemetryEnabled() then return end
  local now = getNow()
  if runtime.activeStep and runtime.activeStep.kind == "hub" then
    markStepArrived(now)
  end
  logQuestEvent(kind, { npc = getNpcId("npc") })
end

function ns.TelemetryOnMobLooted(npcId, lootedItemIds)
  if not ns.IsTelemetryEnabled() then return end
  local now = getNow()
  runtime.lastActiveTs = now
  if runtime.activeStep then
    runtime.activeStep.kills = (runtime.activeStep.kills or 0) + 1
  end
  if runtime.curCombat then
    runtime.curCombat.kills = (runtime.curCombat.kills or 0) + 1
  end

  -- Check if any active-step optional item-drop accept quest targets this npcId
  local step = runtime.activeStepRef
  if not step or not step.tasks then return end
  local itemSet = {}
  if lootedItemIds then
    for i = 1, #lootedItemIds do
      itemSet[lootedItemIds[i]] = true
    end
  end
  for ti = 1, #step.tasks do
    local task = step.tasks[ti]
    if task.type == "accept" and task.itemId and task.npcIds and ns.EvalOnlyIf(task.onlyIf, task) then
      local matched = false
      for ni = 1, #task.npcIds do
        if task.npcIds[ni] == npcId then matched = true; break end
      end
      if matched then
        local q = task.questId
        local alreadyHas = ns.IsQuestCompleted(q)
          or (C_QuestLog and C_QuestLog.IsOnQuest and C_QuestLog.IsOnQuest(q))
        if not alreadyHas then
          local dropped = itemSet[task.itemId] == true
            or (C_Item and C_Item.GetItemCount and (C_Item.GetItemCount(task.itemId) or 0) >= 1)
          logQuestEvent(dropped and "drop_hit" or "drop_miss", {
            q = q,
            item = task.itemId,
            npc = npcId,
          })
        end
      end
    end
  end
end

function ns.TelemetryOnCombatStart()
  if not ns.IsTelemetryEnabled() then return end
  local sess = ensureSession()
  if not sess then return end
  local now = getNow()
  runtime.lastActiveTs = now
  local pm, px, py = safePlayerPos()
  if pm then recordMapMeta(pm) end
  local tLvl = nil
  local tNpc = nil
  if safeBool(UnitExists, "target") and safeBool(UnitCanAttack, "player", "target") then
    tLvl = safeNum(UnitLevel, "target")
    tNpc = getNpcId("target")
  end
  runtime.curCombat = {
    startNow = now,
    t = relTime(now),
    stepId = runtime.activeStep and runtime.activeStep.stepId or nil,
    lvl = safeNum(UnitLevel, "player") or 1,
    tLvl = tLvl,
    tNpc = tNpc,
    kills = 0,
    died = false,
    inGroup = safeBool(IsInGroup),
    m = pm,
    x = px and round4(px) or nil,
    y = py and round4(py) or nil,
  }
end

function ns.TelemetryOnCombatEnd(died)
  if not ns.IsTelemetryEnabled() then return end
  local c = runtime.curCombat
  if not c then return end
  local now = getNow()
  runtime.lastActiveTs = now
  local dur = round2(math.max(0, now - c.startNow))
  c.dur = dur
  c.died = died == true or c.died
  if safeBool(IsInGroup) then c.inGroup = true end
  c.startNow = nil

  local sess = runtime.session
  if sess then
    sess.combats[#sess.combats + 1] = c
  end
  if runtime.activeStep then
    runtime.activeStep.combatSec = (runtime.activeStep.combatSec or 0) + dur
    if runtime.activeStep.arrivedTs == nil then
      runtime.activeStep.travelCombatSec = (runtime.activeStep.travelCombatSec or 0) + dur
    end
  end
  runtime.curCombat = nil
end

function ns.TelemetryOnPlayerDead()
  if not ns.IsTelemetryEnabled() then return end
  local sess = ensureSession()
  if not sess then return end
  local now = getNow()
  runtime.lastActiveTs = now
  if runtime.curCombat then
    ns.TelemetryOnCombatEnd(true)
  end
  closeTrackSegment()

  local pm, px, py = safePlayerPos()
  if pm then recordMapMeta(pm) end
  local st = runtime.activeStep
  local isDs = st and st.kind == "death_skip" or false
  if st then
    st.deaths = (st.deaths or 0) + 1
  end

  local rec = {
    t = relTime(now),
    _deadNow = now,
    stepId = st and st.stepId or nil,
    isDs = isDs,
    lvl = safeNum(UnitLevel, "player") or 1,
    pullSec = (isDs and st) and round2(math.max(0, relTime(now) - st.startTs)) or nil,
    relSec = nil,
    resSec = nil,
    rezSick = false,
    dm = pm,
    dx = px and round4(px) or nil,
    dy = py and round4(py) or nil,
    dsz = getSubZone(),
    gm = nil,
    gx = nil,
    gy = nil,
    gsz = nil,
  }
  sess.deaths[#sess.deaths + 1] = rec
  runtime.curDeath = rec
end

function ns.TelemetryOnPlayerAliveOrUnghost()
  if not ns.IsTelemetryEnabled() then return end
  local d = runtime.curDeath
  if not d then return end
  local now = getNow()
  local pm, px, py = safePlayerPos()
  if pm then recordMapMeta(pm) end
  local isGhost = safeBool(UnitIsGhost, "player")

  if isGhost then
    -- Player just released spirit and spawned at graveyard!
    if d.gm == nil and pm and px and py then
      d.relSec = round2(math.max(0, now - d._deadNow))
      d.gm = pm
      d.gx = round4(px)
      d.gy = round4(py)
      d.gsz = getSubZone()
      closeTrackSegment()
    end
  else
    -- Player resurrected!
    d.resSec = round2(math.max(0, now - d._deadNow))
    d.rezSick = hasRezSickness()
    if d.gm == nil and pm and px and py then
      -- Direct res (e.g. instant Spirit Healer or soulstone/ankh)
      d.gm = pm
      d.gx = round4(px)
      d.gy = round4(py)
      d.gsz = getSubZone()
    end
    d._deadNow = nil
    runtime.curDeath = nil
    closeTrackSegment()
  end
end

function ns.TelemetryPoll(now)
  if not ns.IsTelemetryEnabled() then return end
  local sess = ensureSession()
  if not sess then return end
  now = now or getNow()
  local pollDt = math.max(0, now - (runtime.lastPollTs or now))
  runtime.lastPollTs = now
  sess.endedAt = getEpoch()

  local pm, px, py = safePlayerPos()
  local onTaxi = safeBool(UnitOnTaxi, "player")

  -- 1. Handle taxi start / end -> log zone_transit and keep flight paths out of walkable tracks
  local justLandedTaxi = false
  if onTaxi and not runtime.onTaxi then
    runtime.onTaxi = true
    closeTrackSegment()
    runtime.taxiStart = {
      t = now,
      m = pm or (runtime.lastZone and runtime.lastZone.m),
      x = px or (runtime.lastZone and runtime.lastZone.x),
      y = py or (runtime.lastZone and runtime.lastZone.y),
      sz = getSubZone(),
    }
    return
  elseif not onTaxi and runtime.onTaxi then
    runtime.onTaxi = false
    justLandedTaxi = true
    closeTrackSegment()
    if runtime.taxiStart and pm and px and py then
      sess.transits[#sess.transits + 1] = {
        t = relTime(now),
        fm = runtime.taxiStart.m,
        fx = runtime.taxiStart.x and round4(runtime.taxiStart.x) or nil,
        fy = runtime.taxiStart.y and round4(runtime.taxiStart.y) or nil,
        fsz = runtime.taxiStart.sz,
        tm = pm,
        tx = round4(px),
        ty = round4(py),
        tsz = getSubZone(),
        dur = round1(math.max(0, now - runtime.taxiStart.t)),
        taxi = true,
      }
    end
    runtime.taxiStart = nil
  elseif onTaxi then
    return
  end

  -- 2. Handle death release detection (in case PLAYER_ALIVE didn't fire on ghost transition)
  if runtime.curDeath and runtime.curDeath.gm == nil and safeBool(UnitIsGhost, "player") then
    ns.TelemetryOnPlayerAliveOrUnghost()
  end

  if not pm or not px or not py then
    closeTrackSegment()
    runtime.lastPoll = nil
    return
  end

  recordMapMeta(pm)
  local cont, wx, wy = getWorldPos(pm, px, py)
  local spd = safeNum(GetUnitSpeed, "player") or 0
  local flags = getMovementFlags()
  local inCombat = bitAnd(flags, FLAG_COMBAT) ~= 0

  -- 3. Detect non-taxi cross-zone border crossings
  if not justLandedTaxi and runtime.lastZone and runtime.lastZone.m and runtime.lastZone.m ~= pm then
    local lz = runtime.lastZone
    local dur = round1(math.max(0, now - lz.t))
    sess.transits[#sess.transits + 1] = {
      t = relTime(now),
      fm = lz.m,
      fx = lz.x and round4(lz.x) or nil,
      fy = lz.y and round4(lz.y) or nil,
      fsz = lz.sz,
      tm = pm,
      tx = round4(px),
      ty = round4(py),
      tsz = getSubZone(),
      dur = dur,
      taxi = false,
    }
    closeTrackSegment()
  end
  runtime.lastZone = { t = now, m = pm, x = px, y = py, c = cont, wx = wx, wy = wy, sz = getSubZone() }

  -- 4. Step arrival & movement distance / idle accounting
  local stepDist = 0
  if runtime.lastPoll then
    local lp = runtime.lastPoll
    local dPoll = worldDist(lp.c, lp.wx, lp.wy, cont, wx, wy, lp.m, lp.x, lp.y, pm, px, py)
    if dPoll and dPoll < math.max(TELEPORT_MIN_YDS, math.max(spd, lp.spd, 14) * math.max(pollDt, 1) * TELEPORT_SPEED_MULT) then
      stepDist = dPoll
    end
  end

  if stepDist >= 1.5 or inCombat then
    runtime.lastActiveTs = now
  end

  local st = runtime.activeStep
  if st then
    if safeBool(IsInGroup) then st.inGroup = true end
    local isAfk = safeBool(UnitIsAFK, "player")
    if isAfk or (not inCombat and (now - runtime.lastActiveTs) >= IDLE_THRESHOLD_SEC) then
      if st.arrivedTs == nil then
        st._travelIdleSec = (st._travelIdleSec or 0) + pollDt
      else
        st._workIdleSec = (st._workIdleSec or 0) + pollDt
      end
      st.idleSec = round2((st._travelIdleSec or 0) + (st._workIdleSec or 0))
    end
    if st.arrivedTs == nil then
      st.travelPathYds = (st.travelPathYds or 0) + stepDist
      if spd > 0.5 and stepDist >= 0.5 then
        st._speedSum = (st._speedSum or 0) + spd
        st._speedSamples = (st._speedSamples or 0) + 1
      end
      local tgt = runtime.activeArrowTarget or st.wp
      if tgt and tgt.mapId and tgt.x and tgt.y then
        local dTgt = ns.GetVectorToTarget(pm, px, py, tgt.mapId, tgt.x, tgt.y)
        local arriveR = (st.kind == "camp" or st.kind == "merged_camp") and 45 or (tgt.radius or 20)
        if dTgt and dTgt <= arriveR then
          markStepArrived(now)
        end
      end
    end
  end

  -- 5. Adaptive trajectory recording (future-proof for route synthesis)
  local lr = runtime.lastRec
  if not lr then
    appendTrackPoint(sess, now, pm, px, py, cont, wx, wy, spd, flags, nil, "start")
    runtime.lastPoll = { t = now, m = pm, x = px, y = py, c = cont, wx = wx, wy = wy, spd = spd, flags = flags }
    return
  end

  local dtRec = now - lr.t
  local dRec = worldDist(lr.c, lr.wx, lr.wy, cont, wx, wy, lr.m, lr.x, lr.y, pm, px, py)

  -- Check genuine spatial/polling discontinuity (map change, teleport, or >12s poll hitch/loading screen)
  local moveDt = math.max(pollDt, 1)
  local dStepCheck = runtime.lastPoll and worldDist(
    runtime.lastPoll.c, runtime.lastPoll.wx, runtime.lastPoll.wy, cont, wx, wy,
    runtime.lastPoll.m, runtime.lastPoll.x, runtime.lastPoll.y, pm, px, py
  ) or dRec
  local maxReasonable = math.max(TELEPORT_MIN_YDS, math.max(spd, lr.spd, 14) * moveDt * TELEPORT_SPEED_MULT)
  if lr.m ~= pm or dRec == nil or (dStepCheck and dStepCheck > maxReasonable) or pollDt > GAP_BREAK_SEC then
    local reason = (lr.m ~= pm) and "map" or ((pollDt > GAP_BREAK_SEC) and "gap" or "teleport")
    closeTrackSegment()
    appendTrackPoint(sess, now, pm, px, py, cont, wx, wy, spd, flags, nil, reason)
    runtime.lastPoll = { t = now, m = pm, x = px, y = py, c = cont, wx = wx, wy = wy, spd = spd, flags = flags }
    return
  end

  local prevTerrain = bitAnd(runtime.lastPoll and runtime.lastPoll.flags or lr.flags, TERRAIN_MASK)
  local curTerrain = bitAnd(flags, TERRAIN_MASK)
  local terrainFlipped = (curTerrain ~= prevTerrain)

  -- Compute movement vector heading from lastRec -> current
  local heading = nil
  if dRec >= 2.0 then
    if cont and lr.c == cont and wx and wy and lr.wx and lr.wy then
      heading = math.atan2(wy - lr.wy, wx - lr.wx)
    else
      heading = math.atan2(-(px - lr.x), -(py - lr.y))
    end
  end

  local isTurn = false
  if dRec >= TURN_MIN_DIST_YDS and heading and lr.heading then
    if angleDiff(lr.heading, heading) >= TURN_ANGLE_RAD then
      isTurn = true
    end
  end

  -- Helper: if player stood still at lr for >= 3s before moving again, emit a departure
  -- timestamp at lastPoll so downstream edge travel times exclude the stationary dwell.
  local function emitDepartureIfDwelt()
    local lp = runtime.lastPoll
    if lp and lp.m == pm and (lp.t - lr.t) >= 3.0 then
      local dPrev = worldDist(lr.c, lr.wx, lr.wy, lp.c, lp.wx, lp.wy, lr.m, lr.x, lr.y, lp.m, lp.x, lp.y)
      if dPrev and dPrev < HEARTBEAT_MIN_DIST_YDS then
        appendTrackPoint(sess, lp.t, lp.m, lp.x, lp.y, lp.c, lp.wx, lp.wy, 0, lp.flags, lr.heading)
      end
    end
  end

  if terrainFlipped then
    -- Emit previous poll point right before the transition if moved or dwelt since lastRec
    local lp = runtime.lastPoll
    if lp and lp.t > lr.t and lp.m == pm then
      local dPrev = worldDist(lr.c, lr.wx, lr.wy, lp.c, lp.wx, lp.wy, lr.m, lr.x, lr.y, lp.m, lp.x, lp.y)
      if dPrev and (dPrev >= 1.5 or (lp.t - lr.t) >= 3.0) then
        appendTrackPoint(sess, lp.t, lp.m, lp.x, lp.y, lp.c, lp.wx, lp.wy, lp.spd, lp.flags, heading)
      end
    end
    appendTrackPoint(sess, now, pm, px, py, cont, wx, wy, spd, flags + FLAG_STATE_FLIP, heading)
  elseif isTurn then
    emitDepartureIfDwelt()
    appendTrackPoint(sess, now, pm, px, py, cont, wx, wy, spd, flags + FLAG_TURN, heading)
  elseif dRec >= DIST_THRESHOLD_YDS then
    emitDepartureIfDwelt()
    appendTrackPoint(sess, now, pm, px, py, cont, wx, wy, spd, flags, heading)
  elseif dtRec >= HEARTBEAT_SEC and dRec >= HEARTBEAT_MIN_DIST_YDS then
    emitDepartureIfDwelt()
    appendTrackPoint(sess, now, pm, px, py, cont, wx, wy, spd, flags, heading)
  end

  runtime.lastPoll = { t = now, m = pm, x = px, y = py, c = cont, wx = wx, wy = wy, spd = spd, flags = flags }
end

function ns.GetTelemetryStats()
  local tdb = ns.InitTelemetryDB()
  local totalSteps, totalQuests, totalCombats, totalDeaths, totalTransits, totalTrackPts = 0, 0, 0, 0, 0, 0
  for i = 1, #tdb.sessions do
    local s = tdb.sessions[i]
    totalSteps = totalSteps + #(s.steps or {})
    totalQuests = totalQuests + #(s.quests or {})
    totalCombats = totalCombats + #(s.combats or {})
    totalDeaths = totalDeaths + #(s.deaths or {})
    totalTransits = totalTransits + #(s.transits or {})
    local tracks = s.tracks or {}
    for ti = 1, #tracks do
      totalTrackPts = totalTrackPts + #(tracks[ti].pts or {})
    end
  end
  local mapCount = 0
  for _ in pairs(tdb.mapMeta) do mapCount = mapCount + 1 end
  return {
    enabled = tdb.enabled ~= false,
    sessions = #tdb.sessions,
    maps = mapCount,
    steps = totalSteps,
    quests = totalQuests,
    combats = totalCombats,
    deaths = totalDeaths,
    transits = totalTransits,
    trackPoints = totalTrackPts,
  }
end

-- Live WoW event & poll driver
if CreateFrame then
  local frame = CreateFrame("Frame")
  local evs = {
    "PLAYER_ENTERING_WORLD",
    "PLAYER_LOGOUT",
    "QUEST_ACCEPTED",
    "QUEST_TURNED_IN",
    "QUEST_LOG_UPDATE",
    "MERCHANT_SHOW",
    "TRAINER_SHOW",
    "PLAYER_REGEN_DISABLED",
    "PLAYER_REGEN_ENABLED",
    "PLAYER_DEAD",
    "PLAYER_ALIVE",
    "PLAYER_UNGHOST",
    "ZONE_CHANGED_NEW_AREA",
  }
  for i = 1, #evs do
    frame:RegisterEvent(evs[i])
  end

  frame:SetScript("OnEvent", function(_, event, arg1, arg2, arg3)
    if event == "PLAYER_ENTERING_WORLD" then
      ns.InitTelemetryDB()
      ensureSession()
    elseif event == "PLAYER_LOGOUT" then
      if runtime.activeStep then
        finishActiveStep(getNow(), false, true)
      end
      if runtime.session then
        runtime.session.endedAt = getEpoch()
      end
    elseif event == "QUEST_ACCEPTED" then
      ns.TelemetryOnQuestAccepted(arg1, arg2)
    elseif event == "QUEST_TURNED_IN" then
      ns.TelemetryOnQuestTurnedIn(arg1, arg2, arg3)
    elseif event == "QUEST_LOG_UPDATE" then
      ns.TelemetryOnQuestLogUpdate()
    elseif event == "MERCHANT_SHOW" then
      ns.TelemetryOnNpcService("vendor")
    elseif event == "TRAINER_SHOW" then
      ns.TelemetryOnNpcService("train")
    elseif event == "PLAYER_REGEN_DISABLED" then
      ns.TelemetryOnCombatStart()
    elseif event == "PLAYER_REGEN_ENABLED" then
      ns.TelemetryOnCombatEnd(false)
    elseif event == "PLAYER_DEAD" then
      ns.TelemetryOnPlayerDead()
    elseif event == "PLAYER_ALIVE" or event == "PLAYER_UNGHOST" then
      ns.TelemetryOnPlayerAliveOrUnghost()
    elseif event == "ZONE_CHANGED_NEW_AREA" then
      ns.TelemetryPoll(getNow())
    end
  end)

  local acc = 0
  frame:SetScript("OnUpdate", function(_, elapsed)
    acc = acc + elapsed
    if acc < POLL_INTERVAL_SEC then return end
    acc = 0
    ns.TelemetryPoll(getNow())
  end)
end
