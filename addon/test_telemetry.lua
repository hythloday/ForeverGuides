-- addon/test_telemetry.lua
-- Offline Lua 5.1 unit & integration tests for Telemetry.lua.
-- Run: luajit addon/test_telemetry.lua (or lua5.1 addon/test_telemetry.lua)

local state = {
  now = 1000.0,
  epoch = 1798825200,
  race = "Human",
  class = "MAGE",
  faction = "Alliance",
  level = 4,
  xp = 500,
  xpMax = 2100,
  rested = 200,
  mapId = 1429,
  x = 0.4800,
  y = 0.4300,
  subzone = "Northshire Valley",
  speed = 7.0,
  falling = false,
  indoors = false,
  swimming = false,
  combat = false,
  ghost = false,
  mounted = false,
  afk = false,
  inGroup = false,
  onTaxi = false,
  rezSick = false,
  npcGuid = "Creature-0-0-0-0-197-000001",
  targetGuid = "Creature-0-0-0-0-6-000099",
  targetLevel = 5,
  targetHostile = true,
  completed = {},
  active = {},
  objectives = {},
  timeAllowed = {},
  items = {},
}

function GetTime() return state.now end
function time() return state.epoch + math.floor(state.now - 1000) end
function GetBuildInfo() return "1.60.1", "55000", "Jan 1 2027", 16001 end
function UnitRace(_) return state.race, state.race end
function UnitClass(_) return state.class, state.class end
function UnitFactionGroup(_) return state.faction end
function UnitLevel(u) return (u == "target") and state.targetLevel or state.level end
function UnitXP(_) return state.xp end
function UnitXPMax(_) return state.xpMax end
function GetXPExhaustion() return state.rested end
function GetSubZoneText() return state.subzone end
function GetRealZoneText() return "Elwynn Forest" end
function GetUnitSpeed(_) return state.speed end
function IsFalling() return state.falling end
function IsIndoors() return state.indoors end
function IsSwimming() return state.swimming end
function UnitAffectingCombat(_) return state.combat end
function UnitIsGhost(_) return state.ghost end
function IsMounted() return state.mounted end
function UnitIsAFK(_) return state.afk end
function IsInGroup() return state.inGroup end
function UnitOnTaxi(_) return state.onTaxi end
function UnitExists(u) return u == "target" and state.targetGuid ~= nil end
function UnitCanAttack(_, u) return u == "target" and state.targetHostile end
function UnitGUID(u)
  if u == "npc" then return state.npcGuid end
  if u == "target" then return state.targetGuid end
  return nil
end

C_UnitAuras = {
  GetPlayerAuraBySpellID = function(spellId)
    if spellId == 15007 and state.rezSick then
      return { spellId = 15007, name = "Resurrection Sickness" }
    end
    return nil
  end,
}

C_QuestLog = {
  IsQuestFlaggedCompleted = function(q) return state.completed[q] == true end,
  IsOnQuest = function(q) return state.active[q] == true end,
  IsComplete = function(_) return false end,
  GetQuestObjectives = function(q) return state.objectives[q] end,
  GetTimeAllowed = function(q) return state.timeAllowed[q] end,
}

-- Linear world projection for Elwynn (1429: 3470 x 2314 yds) and Westfall (1436: 3500 x 2333 yds)
C_Map = {
  GetBestMapForUnit = function(_) return state.mapId end,
  GetPlayerMapPosition = function(_, _)
    if not state.x or not state.y then return nil end
    return { GetXY = function() return state.x, state.y end }
  end,
  GetMapInfo = function(mid)
    if mid == 1429 then return { name = "Elwynn Forest" } end
    if mid == 1436 then return { name = "Westfall" } end
    return nil
  end,
  GetMapWorldSize = function(mid)
    if mid == 1429 then return 3470.8, 2314.6 end
    if mid == 1436 then return 3499.9, 2333.3 end
    return nil, nil
  end,
  GetWorldPosFromMapPos = function(mid, pos)
    if mid == 1429 then
      -- World +X = North (map -Y), World +Y = West (map -X)
      return 0, { x = -8000 - pos.y * 2314.6, y = 1000 - pos.x * 3470.8 }
    elseif mid == 1436 then
      return 0, { x = -9000 - pos.y * 2333.3, y = 3000 - pos.x * 3499.9 }
    end
    return nil, nil
  end,
}

C_Item = {
  GetItemCount = function(id) return state.items[id] or 0 end,
}

-- Load addon modules
local ns = {}
assert(loadfile("addon/Core.lua"))("ForeverGuide", ns)
assert(loadfile("addon/Engine.lua"))("ForeverGuide", ns)
assert(loadfile("addon/Telemetry.lua"))("ForeverGuide", ns)

-- Synthetic guide with hub -> merged camp -> death-skip -> hub
local guide = {
  id = "test_elwynn",
  title = "Test Elwynn",
  faction = "Alliance",
  minLevel = 1,
  maxLevel = 12,
  meta = { compiledAt = "2027-01-01T00:00:00Z", questieDbCommit = "abc123" },
  steps = {
    {
      id = "s001",
      title = "Hub: Marshal McBride",
      waypoint = { mapId = 1429, x = 0.4800, y = 0.4300 },
      tasks = {
        { type = "accept", questId = 7, npcId = 197, npcName = "Marshal McBride", label = "Accept [Kobold Camp Cleanup]" },
        { type = "accept", questId = 257, npcId = 197, npcName = "Marshal McBride", label = "Accept [Timed Test]" },
      },
    },
    {
      id = "s002",
      title = "Kobold Camp Cleanup (+1 merged)",
      waypoint = { mapId = 1429, x = 0.5000, y = 0.3700 },
      tasks = {
        { type = "complete", questId = 7, label = "Kill Kobold Vermin" },
        { type = "accept", questId = 91741, itemId = 247834, npcIds = { 6 }, optional = true, label = "Loot [Nibbled-On Book]" },
      },
    },
    {
      id = "s003",
      title = "Death-Skip to Graveyard",
      waypoint = { mapId = 1429, x = 0.4810, y = 0.4290, radius = 40 },
      tasks = {
        { type = "goto", label = "Die & resurrect at Spirit Healer" },
      },
    },
    {
      id = "s004",
      title = "Hub: Marshal McBride",
      waypoint = { mapId = 1429, x = 0.4800, y = 0.4300 },
      tasks = {
        { type = "turnin", questId = 7, npcId = 197, npcName = "Marshal McBride", label = "Turn in [Kobold Camp Cleanup]" },
      },
    },
  },
}
ns.RegisterGuide(guide)
ns.SetActiveGuide(guide.id)

-- 1. Start s001 right at hub -> immediate arrival, mapMeta populated
ns.TelemetrySyncActiveStep(guide, guide.steps[1], { mapId = 1429, x = 0.4800, y = 0.4300, radius = 15 })
ns.TelemetryPoll(state.now)

local tdb = ForeverGuideTelemetryDB
assert(tdb and tdb.schemaVersion == 1, "Expected schemaVersion 1")
assert(#tdb.sessions == 1, "Expected 1 session")
local sess = tdb.sessions[1]
assert(sess.guideId == "test_elwynn", "Expected guideId")
assert(tdb.mapMeta[1429] and tdb.mapMeta[1429].worldW == 3470.8 and tdb.mapMeta[1429].cont == 0,
  "Expected mapMeta with world size and continent corners")
assert(#sess.steps == 1 and sess.steps[1].kind == "hub" and sess.steps[1].arrivedTs == 0,
  "Expected immediate arrival at s001 hub")

-- Accept quest 7 and timed quest 257 (900s limit)
state.now = state.now + 2.0
state.active[7] = true
ns.TelemetryOnQuestAccepted(1, 7)

state.now = state.now + 1.5
state.timeAllowed[257] = 900
state.active[257] = true
ns.TelemetryOnQuestAccepted(2, 257)
assert(tdb.questMeta[257] and tdb.questMeta[257].limitSec == 900, "Expected timed quest limit recorded in questMeta")

-- 2. Advance to merged camp s002 (~155 yds north-east). Walk north, make a 90-deg turn east,
--    drop off a cliff (IsFalling flip), enter a cave (IsIndoors flip), and arrive.
state.now = state.now + 1.0
ns.TelemetrySyncActiveStep(guide, guide.steps[2], { mapId = 1429, x = 0.5000, y = 0.3700, radius = 45 })
assert(sess.steps[1].workSec == 4.5, "Expected s001 workSec = 4.5, got " .. tostring(sess.steps[1].workSec))
assert(sess.steps[2].kind == "merged_camp" and sess.steps[2].arrivedTs == nil, "Expected s002 travel phase")

-- Stationary polls should NOT add redundant track points
local trackPtsBefore = #sess.tracks[1].pts
for _ = 1, 5 do
  state.now = state.now + 1.0
  ns.TelemetryPoll(state.now)
end
assert(#sess.tracks[1].pts == trackPtsBefore, "Stationary polls must not spam track points")

-- Walk north 4 steps (~24 yds each -> hits DIST_THRESHOLD_YDS = 20)
for i = 1, 4 do
  state.now = state.now + 3.0
  state.y = state.y - 0.010 -- ~23.1 yds north
  ns.TelemetryPoll(state.now)
end
assert(#sess.tracks[1].pts > trackPtsBefore + 2, "Expected distance-triggered track points")

-- Sharp 90-degree turn east (~10 yds -> hits TURN_MIN_DIST_YDS = 6 & TURN_ANGLE_RAD)
state.now = state.now + 1.5
state.x = state.x + 0.003 -- ~10.4 yds east
ns.TelemetryPoll(state.now)
local turnPt = sess.tracks[1].pts[#sess.tracks[1].pts]
local turnFlags = tonumber(turnPt:match("(%d+)$"))
assert(turnFlags and math.floor(turnFlags / 128) % 2 == 1, "Expected FLAG_TURN (128) on 90-deg turn, got " .. tostring(turnPt))

-- Cliff jump-down: IsFalling flips true -> false
state.now = state.now + 1.0
state.x = state.x + 0.002
state.falling = true
ns.TelemetryPoll(state.now)
local fallStartPt = sess.tracks[1].pts[#sess.tracks[1].pts]
local fallStartFlags = tonumber(fallStartPt:match("(%d+)$"))
assert(fallStartFlags and fallStartFlags % 2 == 1 and math.floor(fallStartFlags / 64) % 2 == 1,
  "Expected FLAG_FALLING + FLAG_STATE_FLIP on cliff drop start, got " .. tostring(fallStartPt))

state.now = state.now + 1.0
state.x = state.x + 0.002
state.falling = false
ns.TelemetryPoll(state.now)

-- Cave entrance: IsIndoors flips true right as we arrive at s002 camp
state.now = state.now + 2.0
state.x = 0.4980
state.y = 0.3750
state.indoors = true
ns.TelemetryPoll(state.now)
local cavePt = sess.tracks[1].pts[#sess.tracks[1].pts]
local caveFlags = tonumber(cavePt:match("(%d+)$"))
assert(caveFlags and math.floor(caveFlags / 2) % 2 == 1 and math.floor(caveFlags / 64) % 2 == 1,
  "Expected FLAG_INDOORS + FLAG_STATE_FLIP at cave entrance, got " .. tostring(cavePt))
assert(sess.steps[2].arrivedTs ~= nil and sess.steps[2].travelPathYds > 100,
  "Expected arrival at s002 with accumulated path yards")

-- 3. Combat + objective tick + drop miss & hit + AFK idle period during s002
state.objectives[7] = { { text = "0/8 Kobold Vermin slain", numFulfilled = 0, numRequired = 8, finished = false } }
ns.TelemetryOnQuestLogUpdate() -- initial seed should not emit obj event

local qCountBefore = #sess.quests
state.combat = true
state.now = state.now + 1.0
ns.TelemetryOnCombatStart()

state.now = state.now + 12.0
state.combat = false
ns.TelemetryOnMobLooted(6, {}) -- drop_miss for item 247834
state.objectives[7][1].numFulfilled = 1
ns.TelemetryOnQuestLogUpdate() -- emits obj tick
ns.TelemetryOnCombatEnd(false)

assert(#sess.combats == 1 and sess.combats[1].dur == 12.0 and sess.combats[1].tLvl == 5 and sess.combats[1].kills == 1,
  "Expected combat encounter recorded with target level & kills")
assert(#sess.quests == qCountBefore + 2, "Expected drop_miss + obj tick in sess.quests")
assert(sess.quests[qCountBefore + 1].ev == "drop_miss" and sess.quests[qCountBefore + 1].item == 247834,
  "Expected drop_miss for item 247834")
assert(sess.quests[qCountBefore + 2].ev == "obj" and sess.quests[qCountBefore + 2].cur == 1,
  "Expected obj tick for quest 7")

-- Loot item drop hit
state.now = state.now + 5.0
ns.TelemetryOnMobLooted(6, { 247834 })
assert(sess.quests[#sess.quests].ev == "drop_hit", "Expected drop_hit when item 247834 is in loot")

-- AFK idle for 30s should be excluded from workSec
state.afk = true
for _ = 1, 6 do
  state.now = state.now + 5.0
  ns.TelemetryPoll(state.now)
end
state.afk = false
assert(sess.steps[2].idleSec >= 29.0, "Expected >=29s AFK idle recorded, got " .. tostring(sess.steps[2].idleSec))

-- 4. Death-skip step s003 -> PLAYER_DEAD -> ghost at GY -> PLAYER_UNGHOST
state.now = state.now + 1.0
ns.TelemetrySyncActiveStep(guide, guide.steps[3], { mapId = 1429, x = 0.4810, y = 0.4290, radius = 40 })
assert(sess.steps[2].workSec < 25.0, "AFK time must be excluded from s002 workSec, got " .. tostring(sess.steps[2].workSec))

state.now = state.now + 7.5
state.subzone = "Echo Ridge Mine"
ns.TelemetryOnPlayerDead()

state.now = state.now + 2.0
state.ghost = true
state.x = 0.4810
state.y = 0.4290
state.indoors = false
state.subzone = "Northshire Valley"
ns.TelemetryOnPlayerAliveOrUnghost()

state.now = state.now + 4.0
state.ghost = false
state.rezSick = false
ns.TelemetryOnPlayerAliveOrUnghost()

assert(#sess.deaths == 1, "Expected 1 death record")
local death = sess.deaths[1]
assert(death.isDs == true and death.pullSec == 7.5 and death.relSec == 2.0 and death.resSec == 6.0 and death.rezSick == false,
  "Unexpected death-skip timing record")
assert(death.dsz == "Echo Ridge Mine" and death.gsz == "Northshire Valley", "Expected death -> graveyard subzone mapping")

-- 5. Turn-in at s004 -> records questXpAwarded and questMeta.xpReward
state.now = state.now + 1.0
ns.TelemetrySyncActiveStep(guide, guide.steps[4], { mapId = 1429, x = 0.4800, y = 0.4300, radius = 15 })
state.xp = 1200
ns.TelemetryOnQuestTurnedIn(7, 450, 100)
assert(sess.steps[4].questXpAwarded == 450, "Expected questXpAwarded = 450")
assert(tdb.questMeta[7] and tdb.questMeta[7].xpReward == 450, "Expected questMeta.xpReward = 450")

-- 6. Taxi transit to Westfall (1436) must NOT add walkable track points and must record transit
local tracksBeforeTaxi = #sess.tracks
state.now = state.now + 2.0
state.onTaxi = true
ns.TelemetryPoll(state.now)

state.now = state.now + 65.0
state.mapId = 1436
state.x = 0.5655
state.y = 0.5264
state.subzone = "Sentinel Hill"
ns.TelemetryPoll(state.now) -- still on taxi -> ignored for tracks
assert(#sess.tracks == tracksBeforeTaxi, "Taxi movement must not create walkable tracks")

state.now = state.now + 25.0
state.onTaxi = false
ns.TelemetryPoll(state.now)
assert(#sess.transits == 1 and sess.transits[1].taxi == true and sess.transits[1].fm == 1429 and sess.transits[1].tm == 1436 and sess.transits[1].dur == 90.0,
  "Expected 90s taxi transit 1429 -> 1436")

-- 7. Stats & Clear
local stats = ns.GetTelemetryStats()
assert(stats.enabled == true and stats.sessions == 1 and stats.steps == 4 and stats.deaths == 1 and stats.transits == 1 and stats.trackPoints >= 6,
  "Unexpected telemetry stats summary")

ns.ClearTelemetryDB()
local cleared = ns.GetTelemetryStats()
assert(cleared.sessions == 0 and cleared.trackPoints == 0, "ClearTelemetryDB should wipe all recorded data")

-- 8. WoW 12.0+ / Interface 16001 secret values during combat must not crash TelemetryPoll or combat hooks
do
  local secretVals = {}
  local origIsSecret = issecretvalue
  local origMathMax = math.max
  issecretvalue = function(v)
    return v ~= nil and secretVals[v] == true
  end
  math.max = function(...)
    local n = select("#", ...)
    for i = 1, n do
      local v = select(i, ...)
      if issecretvalue(v) then
        error("attempt to perform numeric conversion on a secret number value")
      end
    end
    return origMathMax(...)
  end

  local SECRET_SPEED = 13.3737
  local SECRET_TLVL = 99
  local SECRET_GUID = "Creature-0-0-0-0-6-SECRET"
  local SECRET_SUBZONE = "Secret Subzone"
  local SECRET_AURA = { spellId = 15007, name = "Resurrection Sickness" }
  secretVals[SECRET_SPEED] = true
  secretVals[SECRET_TLVL] = true
  secretVals[SECRET_GUID] = true
  secretVals[SECRET_SUBZONE] = true
  secretVals[SECRET_AURA] = true

  -- Start fresh step & poll out of combat first to populate lastPoll / lastRec
  state.mapId = 1429
  state.x = 0.4800
  state.y = 0.4300
  state.speed = 7.0
  state.combat = false
  state.afk = false
  state.subzone = "Northshire Valley"
  ns.TelemetrySyncActiveStep(guide, guide.steps[2], { mapId = 1429, x = 0.5000, y = 0.3700, radius = 45 })
  ns.TelemetryPoll(state.now)

  -- Enter combat where GetUnitSpeed, UnitLevel("target"), UnitGUID("target"), GetSubZoneText, UnitIsAFK return secret values
  state.combat = true
  state.speed = SECRET_SPEED
  state.targetLevel = SECRET_TLVL
  state.targetGuid = SECRET_GUID
  state.subzone = SECRET_SUBZONE
  local origUnitIsAFK = UnitIsAFK
  local secretAfkToken = {}
  secretVals[secretAfkToken] = true
  UnitIsAFK = function() return secretAfkToken end

  ns.TelemetryOnCombatStart()
  for i = 1, 4 do
    state.now = state.now + 0.5
    state.y = state.y - 0.002
    ns.TelemetryPoll(state.now)
  end
  ns.TelemetryOnCombatEnd(false)

  -- Verify death / rez sickness check handles secret aura payload
  local origGetAura = C_UnitAuras.GetPlayerAuraBySpellID
  C_UnitAuras.GetPlayerAuraBySpellID = function() return SECRET_AURA end
  state.now = state.now + 1.0
  ns.TelemetryOnPlayerDead()
  state.now = state.now + 2.0
  state.ghost = false
  ns.TelemetryOnPlayerAliveOrUnghost()

  -- Restore globals before assertions
  UnitIsAFK = origUnitIsAFK
  C_UnitAuras.GetPlayerAuraBySpellID = origGetAura
  math.max = origMathMax
  issecretvalue = origIsSecret

  local s2 = ForeverGuideTelemetryDB.sessions[1]
  assert(s2 and #s2.combats == 1, "Expected 1 combat recorded under secret values")
  assert(s2.combats[1].tLvl == nil and s2.combats[1].tNpc == nil,
    "Secret target level/GUID must be discarded instead of stored or crashing")
  assert(s2.steps[1].idleSec == 0,
    "Secret UnitIsAFK value must not trigger false AFK idle time, got " .. tostring(s2.steps[1].idleSec))
  assert(s2.deaths[1] and s2.deaths[1].rezSick == false,
    "Secret aura table must safely evaluate to rezSick=false")
end

print("ALL TELEMETRY TESTS PASSED")
