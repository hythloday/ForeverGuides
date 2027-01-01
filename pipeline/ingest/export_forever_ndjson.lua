-- pipeline/ingest/export_forever_ndjson.lua
-- Streams merged Forever QuestieDB + support tables as NDJSON to stdout.
-- Run with QuestieDB's bundled Lua 5.1 binary:
--   ./data/QuestieDB/tools/lua-binary/linux-x64/lua pipeline/ingest/export_forever_ndjson.lua

local base = arg[1] or "data/QuestieDB"

-- Minimal deterministic JSON encoder for Lua 5.1
local escapeMap = {
  ['"'] = '\\"',
  ['\\'] = '\\\\',
  ['\b'] = '\\b',
  ['\f'] = '\\f',
  ['\n'] = '\\n',
  ['\r'] = '\\r',
  ['\t'] = '\\t',
}

local function encodeString(s)
  return '"' .. s:gsub('[%z\1-\31\\"]', function(c)
    return escapeMap[c] or string.format('\\u%04x', string.byte(c))
  end) .. '"'
end

local function isArray(t)
  local maxIdx = 0
  local count = 0
  for k, _ in pairs(t) do
    if type(k) ~= "number" or k < 1 or math.floor(k) ~= k then
      return false
    end
    if k > maxIdx then maxIdx = k end
    count = count + 1
  end
  -- Treat sparse tables (e.g. {[3] = {...}} in startedBy/objectives) as objects
  return count > 0 and maxIdx == count
end

local function encodeJson(v)
  local tv = type(v)
  if tv == "nil" then
    return "null"
  elseif tv == "boolean" then
    return v and "true" or "false"
  elseif tv == "number" then
    if v ~= v or v == math.huge or v == -math.huge then
      return "null"
    end
    if v == math.floor(v) and math.abs(v) < 9007199254740992 then
      return string.format("%.0f", v)
    end
    return tostring(v)
  elseif tv == "string" then
    return encodeString(v)
  elseif tv == "table" then
    if next(v) == nil then
      return "[]"
    end
    if isArray(v) then
      local parts = {}
      for i = 1, #v do
        parts[i] = encodeJson(v[i])
      end
      return "[" .. table.concat(parts, ",") .. "]"
    else
      local parts = {}
      for k, val in pairs(v) do
        if val ~= nil then
          parts[#parts + 1] = encodeString(tostring(k)) .. ":" .. encodeJson(val)
        end
      end
      return "{" .. table.concat(parts, ",") .. "}"
    end
  end
  return "null"
end

local function emit(recordType, id, data)
  io.write('{"t":', encodeString(recordType), ',"id":', encodeJson(id), ',"d":', encodeJson(data), '}\n')
end

-- 1. Zones: areaIdToUiMapId, subZoneToParentZone, dungeons
local ZoneDB = { private = {} }
local Expansions = { Current = 1, Era = 1, Tbc = 2, Wotlk = 3, Cata = 4, MoP = 5 }
UnitFactionGroup = function(_) return "Alliance" end
QuestieLoader = {
  CreateModule = function(_, _) return ZoneDB end,
  ImportModule = function(_, name)
    if name == "Expansions" then return Expansions end
    return ZoneDB
  end,
}
dofile(base .. "/support/Forever/Zones/areaIdToUiMapId.lua")
dofile(base .. "/support/Forever/Zones/subZoneToParentZone.lua")
dofile(base .. "/support/Forever/Zones/dungeons.lua")

local areaToUi = assert(loadstring(ZoneDB.private.areaIdToUiMapId))()
local areaToUiOverride = assert(loadstring(ZoneDB.private.areaIdToUiMapIdOverride))()
for k, v in pairs(areaToUiOverride) do
  areaToUi[k] = v
end
for areaId, uiMapId in pairs(areaToUi) do
  emit("area_map", areaId, uiMapId)
end

local subToParent = assert(loadstring(ZoneDB.private.subZoneToParentZone))()
local subToParentOverride = assert(loadstring(ZoneDB.private.subZoneToParentZoneOverride))()
for k, v in pairs(subToParentOverride) do
  subToParent[k] = v
end
for subId, parentId in pairs(subToParent) do
  emit("subzone", subId, parentId)
end

if ZoneDB.private.dungeons then
  for areaId, entry in pairs(ZoneDB.private.dungeons) do
    emit("dungeon", areaId, entry)
  end
end

-- 2. QuestXP (classic base + Forever player traces)
local QuestXP = { db = {} }
QuestieLoader = {
  CreateModule = function(_, _) return QuestXP end,
  ImportModule = function(_, _) return QuestXP end,
}
dofile(base .. "/support/Forever/QuestXP/xpDB-classic.lua")
dofile(base .. "/support/Forever/QuestXP/xpDB-traces.lua")
for qid, row in pairs(QuestXP.db) do
  emit("quest_xp", qid, row)
end

-- 3. Drop rates (Wowhead classic base + numeric Era corrections)
local dropMod = {}
local DropDB = { correctionKeys = { WOWHEAD = -1, PSERVER = -2 } }
QuestieLoader = {
  CreateModule = function(_, _) return dropMod end,
  ImportModule = function(_, name)
    if name == "DropDB" then return DropDB end
    return dropMod
  end,
}
dofile(base .. "/support/Forever/DropTables/classicItemDrops.lua")
local drops = assert(loadstring(dropMod.wowheadData))()
dofile(base .. "/support/Forever/DropTables/itemDropCorrections.lua")
if dropMod.Era then
  for itemId, npcMap in pairs(dropMod.Era) do
    for npcId, rate in pairs(npcMap) do
      if type(rate) == "number" and rate >= 0 then
        drops[itemId] = drops[itemId] or {}
        drops[itemId][npcId] = rate
      end
    end
  end
end
for itemId, npcMap in pairs(drops) do
  emit("drop_rates", itemId, npcMap)
end

-- 4. Core merged Forever entity tables
local combined = base .. "/src/corrections/Forever/combined"

local quests = dofile(combined .. "/foreverQuestDB.lua")
for id, row in pairs(quests) do
  emit("quest", id, row)
end
quests = nil
collectgarbage()

local npcs = dofile(combined .. "/foreverNpcDB.lua")
for id, row in pairs(npcs) do
  emit("npc", id, row)
end
npcs = nil
collectgarbage()

local items = dofile(combined .. "/foreverItemDB.lua")
for id, row in pairs(items) do
  emit("item", id, row)
end
items = nil
collectgarbage()

local objects = dofile(combined .. "/foreverObjectDB.lua")
for id, row in pairs(objects) do
  emit("object", id, row)
end
