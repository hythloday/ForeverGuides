-- addon/test_addon.lua
-- Offline Lua 5.1 integration test for Core.lua + Engine.lua + all compiled Guides/*.lua.
-- Run: ./data/QuestieDB/tools/lua-binary/linux-x64/lua addon/test_addon.lua

-- 1. Stub WoW: Forever (16001) runtime APIs
local state = {
  race = "Human",
  class = "MAGE",
  faction = "Alliance",
  level = 1,
  xp = 0,
  mapId = 1429,
  x = 0.4817,
  y = 0.4294,
  completed = {},
  active = {},
  objectives = {},
  items = {},
}

function UnitRace(_) return state.race, state.race end
function UnitClass(_) return state.class, state.class end
function UnitFactionGroup(_) return state.faction end
function UnitLevel(_) return state.level end
function UnitXP(_) return state.xp end
function UnitOnTaxi(_) return state.onTaxi == true end
function GetBindLocation() return "Northshire" end
function GetPlayerFacing() return 0 end

C_QuestLog = {
  IsQuestFlaggedCompleted = function(q) return state.completed[q] == true end,
  IsOnQuest = function(q) return state.active[q] == true end,
  IsComplete = function(q) return false end,
  GetQuestObjectives = function(q) return state.objectives[q] end,
}

C_Map = {
  GetBestMapForUnit = function(_) return state.mapId end,
  GetPlayerMapPosition = function(_, _)
    return { GetXY = function() return state.x, state.y end }
  end,
  GetMapWorldSize = function(_) return 3470, 2314 end,
}

C_Item = {
  GetItemCount = function(id) return state.items[id] or 0 end,
}

-- 2. Load addon Core + Engine + AutoAccept + all compiled guides
local ns = {}
assert(loadfile("addon/Core.lua"))("ForeverGuide", ns)
assert(loadfile("addon/Engine.lua"))("ForeverGuide", ns)
assert(loadfile("addon/AutoAccept.lua"))("ForeverGuide", ns)
assert(loadfile("addon/Debug.lua"))("ForeverGuide", ns)

local guideFiles = {
  "addon/Guides/alliance_elwynn_01_12.lua",
  "addon/Guides/alliance_zephras_01_12.lua",
  "addon/Guides/alliance_westfall_10_20.lua",
  "addon/Guides/alliance_duskwood_18_30.lua",
  "addon/Guides/alliance_duskwood_18_30_ah.lua",
  "addon/Guides/alliance_dungeon_the_deadmines.lua",
  "addon/Guides/horde_tirisfal_01_12.lua",
  "addon/Guides/horde_dungeon_wailing_caverns.lua",
}
for _, path in ipairs(guideFiles) do
  assert(loadfile(path))("ForeverGuide", ns)
end
assert(#ns.guideOrder == #guideFiles, "All guides should register")

-- 3. Auto-select default guide for Level 1 Alliance Human Mage
local active = ns.GetActiveGuide()
assert(active and active.id == "alliance_elwynn_01_12", "Expected Elwynn for Lvl 1 Human, got " .. tostring(active and active.id))

local vis = ns.GetVisibleSteps(active, 4)
assert(#vis == 4 and vis[1].id == "s001", "Expected s001 first")

-- 4. Complete s001 tasks via WoW API state -> auto-advances to merged camp s002
for _, t in ipairs(vis[1].tasks) do
  if t.type == "accept" then state.active[t.questId] = true end
  if t.type == "turnin" then state.completed[t.questId] = true; state.active[t.questId] = nil end
end
vis = ns.GetVisibleSteps(active, 4)
assert(vis[1].id == "s002", "Expected auto-advance to merged camp s002, got " .. tostring(vis[1].id))

-- 5. Verify merged camp arrow target:
--    With incomplete tasks in merged camp s002 (q=7 + q=33), arrow points to overlap centroid with effort-phrased label
local wpAll = ns.ResolveArrowTarget(active, vis[1])
assert(wpAll and wpAll.mapId == 1429, "Expected valid arrow target on Elwynn")
assert(wpAll.label == "Kill Kobold Vermin & Wolves", "Expected effort-phrased merged camp arrow label, got " .. tostring(wpAll.label))

--    Finish q=7 and q=33 -> advances to item-started accept 91741 (Nibbled-On Book) with effort label 'Kill Kobolds'
state.completed[7] = true
state.completed[33] = true
vis = ns.GetVisibleSteps(active, 4)
local wpLast = ns.ResolveArrowTarget(active, vis[1])
assert(wpLast and wpLast.label == "Kill Kobolds", "Expected effort arrow label 'Kill Kobolds' for 91741, got " .. tostring(wpLast and wpLast.label))

--    Once item 247834 (Nibbled-On Book) is in bags, arrow switches to "Use Nibbled-On Book"
state.items[247834] = 1
local wpInBags = ns.ResolveArrowTarget(active, vis[1])
assert(wpInBags and wpInBags.label == "Use Nibbled-On Book", "Expected 'Use Nibbled-On Book' when item is in bags, got " .. tostring(wpInBags and wpInBags.label))
state.items[247834] = nil

--    Loot & accept 91741 -> advances to Marshal McBride hub (which has Lvl 2 class trainers!)
state.active[91741] = true
state.level = 2
vis = ns.GetVisibleSteps(active, 2)
assert(vis[1] and vis[1].title == "Hub: Marshal McBride", "Expected advance to Marshal McBride hub, got " .. tostring(vis[1] and vis[1].title))

-- 6. Verify class-filtered trainer task: Mage sees ONLY Mage trainer, and lastTrainedLevel auto-skips it
local visibleTrainers = 0
for ti, t in ipairs(vis[1].tasks) do
  if t.type == "train" and ns.EvalOnlyIf(t.onlyIf) then
    visibleTrainers = visibleTrainers + 1
    assert(t.onlyIf.classes[1] == "Mage", "Mage should only see Mage trainer")
    local done = ns.EvalTask(active.id, vis[1], ti, t)
    assert(not done, "Mage trainer should be incomplete before training")
  end
end
assert(visibleTrainers == 1, "Expected exactly 1 visible trainer task for Mage, got " .. visibleTrainers)

ForeverGuideCharDB.lastTrainedLevel = 2
for ti, t in ipairs(vis[1].tasks) do
  if t.type == "train" and ns.EvalOnlyIf(t.onlyIf) then
    local done = ns.EvalTask(active.id, vis[1], ti, t)
    assert(done, "Mage trainer should auto-complete after lastTrainedLevel = 2")
  end
end

-- 7. Verify cross-zone vector resolution on same continent vs different continent
C_Map.GetWorldPosFromMapPos = function(mapId, pos)
  if mapId == 1453 then -- Stormwind (Eastern Kingdoms = 0)
    return 0, { x = -8800 - (pos.y - 0.5) * 1000, y = 600 - (pos.x - 0.5) * 1500 }
  elseif mapId == 1436 then -- Westfall (Eastern Kingdoms = 0, south-west of Stormwind)
    return 0, { x = -10500 - (pos.y - 0.5) * 2000, y = 1100 - (pos.x - 0.5) * 3000 }
  elseif mapId == 1411 then -- Durotar (Kalimdor = 1)
    return 1, { x = 0, y = 0 }
  end
  return nil, nil
end

local dCross, dNorth, dWest = ns.GetVectorToTarget(1453, 0.5, 0.5, 1436, 0.5, 0.5)
assert(dCross and dCross > 1700 and dCross < 1800, "Expected ~1772 yd from Stormwind to Westfall, got " .. tostring(dCross))
assert(dNorth < 0 and dWest > 0, "Westfall should be south-west of Stormwind")

local dDiffCont = ns.GetVectorToTarget(1453, 0.5, 0.5, 1411, 0.5, 0.5)
assert(dDiffCont == nil, "Different continent should return nil vector")

-- 8. Verify AutoAccept (GOSSIP_SHOW, QUEST_GREETING, QUEST_DETAIL, Shift bypass, toggle)
-- Reset state to fresh Lvl 1 Human on s001
state.level = 1
state.completed = {}
state.active = {}
ForeverGuideCharDB.manualDone = {}
ForeverGuideCharDB.autoAccept = nil
assert(ns.InitDB().autoAccept == true, "autoAccept should default to true")

local shiftHeld = false
local now = 100.0
local currentNpcGuid = "Creature-0-0-0-0-823-000001"
local gossipQuests = {}
local greetingQuests = {}
local detailQuestId = nil
local detailQuestTitle = nil
local selectedGossipQuestId = nil
local selectedGreetingIndex = nil
local acceptedCount = 0
local closedGossipCount = 0
local closedQuestCount = 0

function IsShiftKeyDown() return shiftHeld end
function GetTime() return now end
function UnitGUID(unit) return unit == "npc" and currentNpcGuid or nil end
C_GossipInfo = {
  GetAvailableQuests = function() return gossipQuests end,
  SelectAvailableQuest = function(qid) selectedGossipQuestId = qid end,
  CloseGossip = function() closedGossipCount = closedGossipCount + 1 end,
}
function GetNumAvailableQuests() return #greetingQuests end
function GetAvailableQuestInfo(i)
  local q = greetingQuests[i]
  return false, 0, false, false, q and q.questID or nil
end
function GetAvailableTitle(i)
  local q = greetingQuests[i]
  return q and q.title or nil
end
function SelectAvailableQuest(i) selectedGreetingIndex = i end
function GetQuestID() return detailQuestId end
function GetTitleText() return detailQuestTitle end
function AcceptQuest() acceptedCount = acceptedCount + 1 end
function CloseQuest() closedQuestCount = closedQuestCount + 1 end

-- 8a. GOSSIP_SHOW ignores unrelated quest (99999) and prereq-gated quest (5261, needs 783 completed)
--     and does NOT close the dialog because no accept happened yet!
gossipQuests = {
  { questID = 99999, title = "Unrelated Quest" },
  { questID = 5261, title = "Eagan Peltskinner" },
}
selectedGossipQuestId = nil
assert(ns.HandleGossipShow() == false and selectedGossipQuestId == nil, "Should ignore unrelated and prereq-gated quests")
assert(closedGossipCount == 0, "Should NOT close gossip when no quests were accepted")

-- 8b. GOSSIP_SHOW selects s001 quest 783
gossipQuests = {
  { questID = 99999, title = "Unrelated Quest" },
  { questID = 783, title = "A Threat Within" },
}
selectedGossipQuestId = nil
assert(ns.HandleGossipShow() == true and selectedGossipQuestId == 783, "Should select quest 783 from gossip")

-- 8c. QUEST_DETAIL accepts 783, ignores 99999
detailQuestId = 99999
detailQuestTitle = "Unrelated Quest"
assert(ns.HandleQuestDetail() == false and acceptedCount == 0 and closedQuestCount == 0, "Should not accept or close unrelated quest")

detailQuestId = 783
detailQuestTitle = "A Threat Within"
assert(ns.HandleQuestDetail() == true and acceptedCount == 1, "Should accept quest 783")
-- Simulate failed accept (QUEST_ACCEPTED never fires): re-opening gossip must NOT close it
gossipQuests = { { questID = 99999, title = "Unrelated Quest" } }
assert(ns.HandleGossipShow() == false and closedGossipCount == 0, "Failed accept must not trigger auto-close")

-- Now simulate successful accept of 783 (Classic 2-arg QUEST_ACCEPTED) -> server re-opens gossip with only unrelated quest -> closes!
assert(ns.HandleQuestDetail() == true and acceptedCount == 2, "Should accept quest 783")
assert(ns.HandleQuestAccepted(1, 783) == true, "Should record successful auto-accept")
state.active[783] = true
now = now + 0.2
assert(ns.HandleGossipShow() == true and closedGossipCount == 1, "Should close gossip after accepting and no wanted quests remain")

-- Talking to the same NPC again immediately after auto-close must NOT close the dialog
assert(ns.HandleGossipShow() == false and closedGossipCount == 1, "Re-talking to NPC after auto-close must stay open")

-- 8d. QUEST_GREETING selects by title fallback when questID is nil, then auto-closes when done
currentNpcGuid = "Creature-0-0-0-0-196-000002"
greetingQuests = {
  { questID = 99999, title = "Unrelated" },
  { questID = nil, title = "Wolves Across the Border" },
}
selectedGreetingIndex = nil
assert(ns.HandleQuestGreeting() == true and selectedGreetingIndex == 2, "Should match quest 33 via title fallback")
detailQuestId = 33
detailQuestTitle = "Wolves Across the Border"
assert(ns.HandleQuestDetail() == true and acceptedCount == 3, "Should accept quest 33")
assert(ns.HandleQuestAccepted(33) == true, "Should also support 1-arg QUEST_ACCEPTED")
state.active[33] = true
-- Server re-opens QUEST_GREETING with only unrelated quest -> closes quest dialog
greetingQuests = { { questID = 99999, title = "Unrelated" } }
now = now + 0.2
assert(ns.HandleQuestGreeting() == true and closedQuestCount == 1, "Should close QUEST_GREETING after accepting and no wanted quests remain")
-- Clicking NPC again stays open
assert(ns.HandleQuestGreeting() == false and closedQuestCount == 1, "Re-talking after QUEST_GREETING close must stay open")

-- 8e. Multi-quest NPC after turning in 783 -> unlocks 5261 and 18 on Deputy Willem, then closes leftover unwanted QUEST_DETAIL
currentNpcGuid = "Creature-0-0-0-0-823-000001"
state.completed[783] = true
state.active[783] = nil
gossipQuests = {
  { questID = 5261, title = "Eagan Peltskinner" },
  { questID = 18, title = "Brotherhood of Thieves" },
}
selectedGossipQuestId = nil
assert(ns.HandleGossipShow() == true and selectedGossipQuestId == 5261, "Should select first unlocked quest 5261")
detailQuestId = 5261
detailQuestTitle = "Eagan Peltskinner"
assert(ns.HandleQuestDetail() == true and ns.HandleQuestAccepted(1, 5261) == true, "Should accept 5261")
state.active[5261] = true
selectedGossipQuestId = nil
now = now + 0.2
assert(ns.HandleGossipShow() == true and selectedGossipQuestId == 18, "Should select second unlocked quest 18 instead of closing")
detailQuestId = 18
detailQuestTitle = "Brotherhood of Thieves"
assert(ns.HandleQuestDetail() == true and ns.HandleQuestAccepted(2, 18) == true, "Should accept 18")
state.active[18] = true
-- Server directly opens leftover unwanted QUEST_DETAIL -> closes it
detailQuestId = 99999
detailQuestTitle = "Unrelated Quest"
now = now + 0.2
assert(ns.HandleQuestDetail() == true and closedQuestCount == 2, "Should close leftover unwanted QUEST_DETAIL after accepting")

-- 8f. Session does not leak to a different NPC or after timeout
currentNpcGuid = "Creature-0-0-0-0-197-000003"
detailQuestId = 7
detailQuestTitle = "Kobold Camp Cleanup"
assert(ns.HandleQuestDetail() == true and ns.HandleQuestAccepted(3, 7) == true, "Should accept 7")
state.active[7] = true
-- Walk to a different NPC -> must NOT close
currentNpcGuid = "Creature-0-0-0-0-999-000004"
gossipQuests = {}
assert(ns.HandleGossipShow() == false and closedGossipCount == 1, "Different NPC must not be auto-closed")

-- 8g. Shift bypass blocks auto-accept and auto-close
shiftHeld = true
selectedGossipQuestId = nil
detailQuestId = 18
assert(ns.HandleGossipShow() == false and selectedGossipQuestId == nil, "Shift should bypass GOSSIP_SHOW")
assert(ns.HandleQuestDetail() == false, "Shift should bypass QUEST_DETAIL")
shiftHeld = false

-- 8h. Setting autoAccept = false disables auto-accept
ForeverGuideCharDB.autoAccept = false
selectedGossipQuestId = nil
assert(ns.HandleGossipShow() == false and selectedGossipQuestId == nil, "Disabled autoAccept should skip GOSSIP_SHOW")
assert(ns.HandleQuestDetail() == false, "Disabled autoAccept should skip QUEST_DETAIL")
ForeverGuideCharDB.autoAccept = true

-- 8i. Verify AutoTurnin (GOSSIP_SHOW, QUEST_GREETING, QUEST_PROGRESS, QUEST_COMPLETE, QUEST_TURNED_IN,
--     reward choice guard, turnin->accept chaining, Shift bypass, autoTurnin toggle)
ForeverGuideCharDB.autoTurnin = nil
assert(ns.InitDB().autoTurnin == true, "autoTurnin should default to true")

-- Reset to Elwynn s001 where 783 (A Threat Within) is accepted and ready to turn in at Marshal McBride,
-- which unlocks 7 (Kobold Camp Cleanup) at the same NPC!
state.race = "Human"
state.class = "MAGE"
state.level = 1
state.completed = {}
state.active = { [783] = true }
ForeverGuideCharDB.manualDone = {}
ns.ResetAutoAcceptSession()

local gossipActiveQuests = {}
local selectedGossipActiveQuestId = nil
local greetingActiveQuests = {}
local selectedGreetingActiveIndex = nil
local progressCompletable = true
local completedProgressCount = 0
local questChoiceCount = 0
local rewardCalls = {}

C_GossipInfo.GetActiveQuests = function() return gossipActiveQuests end
C_GossipInfo.SelectActiveQuest = function(qid) selectedGossipActiveQuestId = qid end
function GetNumActiveQuests() return #greetingActiveQuests end
function GetActiveQuestID(i)
  local q = greetingActiveQuests[i]
  return q and q.questID or nil
end
function GetActiveTitle(i)
  local q = greetingActiveQuests[i]
  if not q then return nil, nil end
  return q.title, q.isComplete
end
function SelectActiveQuest(i) selectedGreetingActiveIndex = i end
function IsQuestCompletable() return progressCompletable end
function CompleteQuest() completedProgressCount = completedProgressCount + 1 end
function GetNumQuestChoices() return questChoiceCount end
function GetQuestReward(choice) rewardCalls[#rewardCalls + 1] = choice end

-- GOSSIP_SHOW ignores incomplete active quest and unrelated completed quest, selects completed wanted turnin 783
currentNpcGuid = "Creature-0-0-0-0-197-000010"
gossipQuests = { { questID = 99999, title = "Unrelated Available" } }
gossipActiveQuests = {
  { questID = 99998, title = "Unrelated Turnin", isComplete = true },
  { questID = 783, title = "A Threat Within", isComplete = false },
}
selectedGossipActiveQuestId = nil
selectedGossipQuestId = nil
assert(ns.HandleGossipShow() == false and selectedGossipActiveQuestId == nil, "Should not select incomplete turnin 783")

-- Now 783 is complete, and an accept quest (33) is also available -> turnin MUST be selected first
gossipQuests = { { questID = 33, title = "Wolves Across the Border" } }
gossipActiveQuests = {
  { questID = 99998, title = "Unrelated Turnin", isComplete = true },
  { questID = 783, title = "A Threat Within", isComplete = true },
}
selectedGossipActiveQuestId = nil
selectedGossipQuestId = nil
assert(ns.HandleGossipShow() == true and selectedGossipActiveQuestId == 783 and selectedGossipQuestId == nil,
  "GOSSIP_SHOW should prioritize completed turnin 783 before accept")

-- QUEST_PROGRESS: ignores unrelated quest, leaves non-completable wanted quest open, advances completable wanted quest
detailQuestId = 99998
detailQuestTitle = "Unrelated Turnin"
progressCompletable = true
assert(ns.HandleQuestProgress() == false and completedProgressCount == 0, "Should ignore unrelated QUEST_PROGRESS")

detailQuestId = 783
detailQuestTitle = "A Threat Within"
progressCompletable = false
assert(ns.HandleQuestProgress() == false and completedProgressCount == 0, "Should not complete non-completable QUEST_PROGRESS")

progressCompletable = true
assert(ns.HandleQuestProgress() == true and completedProgressCount == 1, "Should call CompleteQuest on completable wanted QUEST_PROGRESS")

-- QUEST_COMPLETE: multiple reward choices (>1) must NOT auto-turnin
questChoiceCount = 2
assert(ns.HandleQuestComplete() == false and #rewardCalls == 0, "Must NOT auto-pick when numChoices > 1")

-- QUEST_COMPLETE: single reward choice (==1) passes 1 to GetQuestReward
questChoiceCount = 1
assert(ns.HandleQuestComplete() == true and #rewardCalls == 1 and rewardCalls[1] == 1, "numChoices == 1 should call GetQuestReward(1)")

-- Failed turnin (bags full, QUEST_TURNED_IN never fires) must NOT trigger auto-close
gossipActiveQuests = {}
gossipQuests = { { questID = 99999, title = "Unrelated" } }
local prevClosedGossip = closedGossipCount
assert(ns.HandleGossipShow() == false and closedGossipCount == prevClosedGossip, "Failed turnin must not trigger auto-close")

-- QUEST_COMPLETE: zero reward choices (==0) passes 0 to GetQuestReward, then QUEST_TURNED_IN activates session
questChoiceCount = 0
assert(ns.HandleQuestComplete() == true and #rewardCalls == 2 and rewardCalls[2] == 0, "numChoices == 0 should call GetQuestReward(0)")
assert(ns.HandleQuestTurnedIn(783) == true, "Should record successful auto-turnin")
state.active[783] = nil
state.completed[783] = true

-- After turning in 783, follow-up quest 7 (Kobold Camp Cleanup) is unlocked on Marshal McBride -> chains into accept!
gossipActiveQuests = {}
gossipQuests = { { questID = 7, title = "Kobold Camp Cleanup" } }
selectedGossipQuestId = nil
now = now + 0.2
assert(ns.HandleGossipShow() == true and selectedGossipQuestId == 7, "Turnin should chain into unlocked accept 7 on same NPC")

-- Accepting 7 and then seeing only unrelated gossip auto-closes the dialog
detailQuestId = 7
detailQuestTitle = "Kobold Camp Cleanup"
assert(ns.HandleQuestDetail() == true and ns.HandleQuestAccepted(1, 7) == true, "Should accept follow-up 7")
state.active[7] = true
gossipQuests = { { questID = 99999, title = "Unrelated" } }
now = now + 0.2
prevClosedGossip = closedGossipCount
assert(ns.HandleGossipShow() == true and closedGossipCount == prevClosedGossip + 1, "Should auto-close gossip after turnin->accept chain")

-- QUEST_GREETING turnin via title fallback (when GetActiveQuestID returns nil) + auto-close after turnin
state.completed[5261] = nil
state.active[5261] = true
currentNpcGuid = "Creature-0-0-0-0-196-000011"
greetingActiveQuests = {
  { questID = nil, title = "Eagan Peltskinner", isComplete = false },
}
greetingQuests = {}
selectedGreetingActiveIndex = nil
assert(ns.HandleQuestGreeting() == false and selectedGreetingActiveIndex == nil, "QUEST_GREETING should ignore incomplete active quest")

greetingActiveQuests = {
  { questID = nil, title = "Unrelated Turnin", isComplete = true },
  { questID = nil, title = "Eagan Peltskinner", isComplete = true },
}
assert(ns.HandleQuestGreeting() == true and selectedGreetingActiveIndex == 2, "QUEST_GREETING should match active quest 5261 via title fallback")

detailQuestId = 5261
detailQuestTitle = "Eagan Peltskinner"
questChoiceCount = 0
assert(ns.HandleQuestComplete() == true and ns.HandleQuestTurnedIn(5261) == true, "Should turn in 5261")
state.active[5261] = nil
state.completed[5261] = true

-- After turnin, a second wanted quest with 2+ reward choices must stay open (NOT auto-closed by active session!)
state.completed[783] = nil
state.active[783] = true
detailQuestId = 783
detailQuestTitle = "A Threat Within"
questChoiceCount = 3
now = now + 0.2
local prevClosedQuest = closedQuestCount
assert(ns.HandleQuestComplete() == false and closedQuestCount == prevClosedQuest,
  "Wanted turnin with multiple reward choices must NOT be auto-closed by active session")

-- Unrelated leftover QUEST_GREETING after turnin auto-closes
state.active[783] = nil
state.completed[783] = true
greetingActiveQuests = { { questID = 99998, title = "Unrelated Turnin", isComplete = true } }
greetingQuests = {}
now = now + 0.2
prevClosedQuest = closedQuestCount
assert(ns.HandleQuestGreeting() == true and closedQuestCount == prevClosedQuest + 1,
  "Should auto-close QUEST_GREETING after turnin when no wanted quests remain")

-- Shift bypass & autoTurnin = false toggle
state.completed[783] = nil
state.active[783] = true
detailQuestId = 783
detailQuestTitle = "A Threat Within"
questChoiceCount = 0
progressCompletable = true
shiftHeld = true
assert(ns.HandleQuestProgress() == false, "Shift should bypass QUEST_PROGRESS")
assert(ns.HandleQuestComplete() == false, "Shift should bypass QUEST_COMPLETE")
shiftHeld = false

ForeverGuideCharDB.autoTurnin = false
assert(ns.HandleQuestProgress() == false, "Disabled autoTurnin should skip QUEST_PROGRESS")
assert(ns.HandleQuestComplete() == false, "Disabled autoTurnin should skip QUEST_COMPLETE")
ForeverGuideCharDB.autoTurnin = true
ns.ResetAutoAcceptSession()

-- 9. Verify NPC subheader grouping, multi-NPC hub title, and hub arrow targeting
state.race = "Dwarf"
state.level = 19
state.mapId = 1436
state.x = 0.5642
state.y = 0.4762
state.completed = {}
state.active = {}
ForeverGuideCharDB.manualDone = {}
assert(ns.SetActiveGuide("alliance_westfall_10_20"), "Should load Westfall guide")
local wfGuide = ns.GetActiveGuide()
assert(ns.GetVisibleSteps(wfGuide, 1)[1], "Expected Westfall to have a visible step")
local wfStep = {
  id = "s_hub_multi",
  title = "Hub: Captain Danuvin",
  waypoint = { mapId = 1436, x = 0.5658, y = 0.4744 },
  tasks = {
    {
      type = "accept",
      questId = 102,
      label = "Accept [Patrolling Westfall]",
      npcId = 821,
      npcName = "Captain Danuvin",
      onlyIf = { maxLevel = 21 },
      waypoint = { mapId = 1436, x = 0.5642, y = 0.4762 },
    },
    {
      type = "accept",
      questId = 12,
      label = "Accept [The People's Militia]",
      npcId = 234,
      npcName = "Gryan Stoutmantle",
      onlyIf = { maxLevel = 24 },
      waypoint = { mapId = 1436, x = 0.5633, y = 0.4752 },
    },
    {
      type = "accept",
      questId = 6181,
      label = "Accept [A Swift Message]",
      npcId = 491,
      npcName = "Quartermaster Lewis",
      onlyIf = { races = { "Human" }, maxLevel = 16 },
      waypoint = { mapId = 1436, x = 0.57, y = 0.4717 },
    },
    {
      type = "accept",
      questId = 166,
      label = "Accept [The Defias Brotherhood] (The Deadmines)",
      npcId = 234,
      npcName = "Gryan Stoutmantle",
      optional = true,
      onlyIf = { questsCompleted = { 155 }, maxLevel = 30 },
      waypoint = { mapId = 1436, x = 0.5633, y = 0.4752 },
    },
  },
}

-- Dwarf at Lvl 19 sees Captain Danuvin (102) and Gryan Stoutmantle (12) -> 2 NPCs
assert(ns.FormatStepTitle(wfStep) == "Quest Hub (2 NPCs)", "Expected multi-NPC hub title, got " .. tostring(ns.FormatStepTitle(wfStep)))
local wfGroups = ns.GroupStepTasks(wfGuide.id, wfStep)
assert(#wfGroups == 2, "Expected 2 NPC groups for Dwarf in Westfall s001, got " .. #wfGroups)
assert(wfGroups[1].npcName == "Captain Danuvin" and #wfGroups[1].items == 1 and not wfGroups[1].allDone)
assert(wfGroups[2].npcName == "Gryan Stoutmantle" and #wfGroups[2].items == 1 and not wfGroups[2].allDone)

-- Standing right next to Captain Danuvin -> arrow points to Captain Danuvin with effort label
local wfArrow1 = ns.ResolveArrowTarget(wfGuide, wfStep)
assert(wfArrow1 and wfArrow1.label == "Talk to Captain Danuvin", "Expected Danuvin effort arrow label, got " .. tostring(wfArrow1 and wfArrow1.label))

-- Accept Patrolling Westfall (102) -> Danuvin group becomes allDone, arrow hands off to Gryan Stoutmantle
state.active[102] = true
wfGroups = ns.GroupStepTasks(wfGuide.id, wfStep)
assert(wfGroups[1].allDone == true, "Danuvin group should be allDone after accepting 102")
assert(wfGroups[2].allDone == false, "Stoutmantle group should still be incomplete")
local wfArrow2 = ns.ResolveArrowTarget(wfGuide, wfStep)
assert(wfArrow2 and wfArrow2.label == "Talk to Gryan Stoutmantle", "Expected Stoutmantle effort arrow label, got " .. tostring(wfArrow2 and wfArrow2.label))

-- Human at Lvl 16 sees 3 NPCs (Danuvin, Stoutmantle, Quartermaster Lewis); with 2 incomplete (12 & 6181),
-- hub arrow targets the nearest remaining NPC (Gryan Stoutmantle) rather than the centroid.
state.race = "Human"
state.level = 16
assert(ns.FormatStepTitle(wfStep) == "Quest Hub (3 NPCs)", "Expected 3 NPCs for Human at Lvl 16, got " .. tostring(ns.FormatStepTitle(wfStep)))
local wfArrow3 = ns.ResolveArrowTarget(wfGuide, wfStep)
assert(wfArrow3 and wfArrow3.label == "Talk to Gryan Stoutmantle", "Expected nearest NPC (Stoutmantle) for Human with 2 hub tasks left, got " .. tostring(wfArrow3 and wfArrow3.label))

-- At Lvl 19, A Swift Message (6181, lvl 10 chain -> maxLevel 16) is skipped as grey, while
-- The People's Militia (12 -> 13 -> 14, max chain lvl 17 -> maxLevel 24) is still kept!
state.level = 19
assert(ns.FormatStepTitle(wfStep) == "Quest Hub (2 NPCs)", "Expected 2 NPCs for Human at Lvl 19 (6181 grey), got " .. tostring(ns.FormatStepTitle(wfStep)))

-- Non-consecutive tasks for the same NPC (12 and optional 166 when 155 completed) merge under one Gryan Stoutmantle subheader
state.completed[155] = true
wfGroups = ns.GroupStepTasks(wfGuide.id, wfStep)
assert(wfGroups[2].npcName == "Gryan Stoutmantle" and #wfGroups[2].items == 2, "Expected both Gryan Stoutmantle quests grouped together, got " .. tostring(wfGroups[2] and #wfGroups[2].items))
assert(wfGroups[2].items[1].taskIdx == 2 and wfGroups[2].items[2].taskIdx == 4, "Expected original task indices preserved")

-- 10. Verify grey-quest skipping + in-log complete/turnin preservation
-- At Lvl 25, Patrolling Westfall (maxLevel 21) and The People's Militia (maxLevel 24) are both grey -> skipped
state.level = 25
state.completed = {}
state.active = {}
ForeverGuideCharDB.manualDone = {}
assert(ns.IsStepComplete(wfGuide.id, wfStep) == true, "Westfall s001 should auto-skip at Lvl 25 when all required quests are grey")

-- AutoAccept must not accept grey quests skipped by maxLevel
local greyById = ns.GetStepAcceptQuests()
assert(not (greyById and greyById[12]), "AutoAccept must not include grey quest 12 at Lvl 25")

-- Complete & turnin tasks are skipped when > maxLevel and NOT in quest log,
-- but remain active if the quest IS already in the player's quest log.
local greyCompleteStep = {
  id = "s_grey_complete",
  title = "Grey Quest Complete",
  tasks = {
    { type = "complete", questId = 22, label = "Complete [Goretusk Liver Pie]", onlyIf = { maxLevel = 18 } },
  },
}
local greyTurninStep = {
  id = "s_grey_turnin",
  title = "Grey Quest Turnin",
  tasks = {
    { type = "turnin", questId = 22, label = "Turn in [Goretusk Liver Pie]", npcName = "Salma Saldean", onlyIf = { maxLevel = 18 } },
  },
}
state.level = 19
state.active = {}
state.completed = {}
assert(ns.IsStepComplete(wfGuide.id, greyCompleteStep) == true, "Grey complete should skip when not in quest log")
assert(ns.IsStepComplete(wfGuide.id, greyTurninStep) == true, "Grey turnin should skip when not in quest log")

state.active[22] = true
assert(ns.IsStepComplete(wfGuide.id, greyCompleteStep) == false, "Grey complete must stay active when quest is already in log")
assert(ns.IsStepComplete(wfGuide.id, greyTurninStep) == false, "Grey turnin must stay active when quest is already in log")

state.active[22] = nil
state.completed[22] = true
assert(ns.IsStepComplete(wfGuide.id, greyCompleteStep) == true, "Grey complete finishes once quest is completed")
assert(ns.IsStepComplete(wfGuide.id, greyTurninStep) == true, "Grey turnin finishes once quest is completed")

-- Single-NPC hub keeps "Hub: <NPC>" title
local singleNpcStep = {
  id = "s_single",
  title = "Hub: Deputy Willem",
  tasks = {
    { type = "accept", questId = 783, label = "Accept [A Threat Within]", npcName = "Deputy Willem" },
  },
}
assert(ns.FormatStepTitle(singleNpcStep) == "Hub: Deputy Willem", "Single-NPC hub should keep Hub: <NPC> title, got " .. tostring(ns.FormatStepTitle(singleNpcStep)))

-- 11. Verify multi-objective quest sublines (live GetQuestObjectives + compiled fallback) and overlap waypoint
state.race = "Human"
state.level = 14
state.mapId = 1436
state.completed = {}
state.active = {}
state.objectives = {}
ForeverGuideCharDB.manualDone = {}
local militiaSteps = {}
local militia13Step = nil
for _, st in ipairs(wfGuide.steps) do
  for _, t in ipairs(st.tasks) do
    if t.type == "complete" and t.questId == 12 then
      militiaSteps[#militiaSteps + 1] = st
    elseif t.type == "complete" and t.questId == 13 and not militia13Step then
      militia13Step = st
    end
  end
end
assert(#militiaSteps >= 1, "Expected Westfall step containing complete quest 12")
-- Waypoints for quest 12 must stay in North/Central Westfall (y < 0.50), NOT Moonbrook (y ~ 0.70)
for _, st in ipairs(militiaSteps) do
  assert(st.waypoint and st.waypoint.y < 0.50, "Expected North/Central Westfall waypoint for quest 12, got y=" .. tostring(st.waypoint and st.waypoint.y))
end

-- Quest 13 (Defias Pillager + Defias Looter, co-located at Moonbrook) remains an unsplit multi-objective task
assert(militia13Step ~= nil, "Expected Westfall step containing unsplit complete quest 13")
local gNotOn = ns.GroupStepTasks(wfGuide.id, militia13Step)
local item13 = nil
for _, grp in ipairs(gNotOn) do
  for _, it in ipairs(grp.items) do
    if it.task.type == "complete" and it.task.questId == 13 then item13 = it; break end
  end
end
assert(item13 and item13.blocked == true and item13.status == "Not on quest", "Expected Not on quest before accepting 13")
assert(item13.sublines and #item13.sublines == 2, "Expected 2 compiled fallback sublines for quest 13")
assert(item13.sublines[1].text == "Kill Defias Pillager" and item13.sublines[2].text == "Kill Defias Looter", "Unexpected fallback sublines")

-- Once active with live GetQuestObjectives, shows live objective text & per-objective done state, and clears redundant status
state.active[13] = true
state.objectives[13] = {
  { text = "Defias Pillager slain: 15/15", numFulfilled = 15, numRequired = 15, finished = true },
  { text = "Defias Looter slain: 4/15", numFulfilled = 4, numRequired = 15, finished = false },
}
local gActive = ns.GroupStepTasks(wfGuide.id, militia13Step)
local item13Active = nil
for _, grp in ipairs(gActive) do
  for _, it in ipairs(grp.items) do
    if it.task.type == "complete" and it.task.questId == 13 then item13Active = it; break end
  end
end
assert(item13Active and not item13Active.done and not item13Active.blocked, "Quest 13 should be active & incomplete")
assert(item13Active.status == nil, "Redundant numeric status should be suppressed when live sublines are shown, got " .. tostring(item13Active.status))
assert(item13Active.sublines and #item13Active.sublines == 2, "Expected 2 live sublines")
assert(item13Active.sublines[1].text == "Defias Pillager slain: 15/15" and item13Active.sublines[1].done == true)
assert(item13Active.sublines[2].text == "Defias Looter slain: 4/15" and item13Active.sublines[2].done == false)

-- Once quest 13 is completed, sublines collapse away
state.completed[13] = true
local gDone = ns.GroupStepTasks(wfGuide.id, militia13Step)
local item13Done = nil
for _, grp in ipairs(gDone) do
  for _, it in ipairs(grp.items) do
    if it.task.type == "complete" and it.task.questId == 13 then item13Done = it; break end
  end
end
assert(item13Done and item13Done.done == true and item13Done.sublines == nil, "Completed task should collapse sublines")

-- 12. Verify BuildDebugReport output in Westfall (player context, task eval, onlyIf reasons, arrow trace, quest log)
state.race = "Human"
state.class = "MAGE"
state.level = 19
state.xp = 4200
state.mapId = 1436
state.x = 0.5642
state.y = 0.4762
state.completed = { [151] = true }
state.active = { [65] = true }
state.objectives = {}
ForeverGuideCharDB.manualDone = { ["alliance_westfall_10_20:s001:99"] = true }
function UnitXPMax(_) return 20800 end
function GetRealZoneText() return "Westfall" end
function GetSubZoneText() return "Sentinel Hill" end
C_Map.GetMapInfo = function(id)
  if id == 1436 then return { name = "Westfall" } end
  return nil
end
C_QuestLog.GetNumQuestLogEntries = function() return 3 end
C_QuestLog.GetInfo = function(i)
  if i == 1 then return { isHeader = true, title = "Westfall" } end
  if i == 2 then return { isHeader = false, questID = 36, title = "Westfall Stew", level = 10, isComplete = false } end
  if i == 3 then return { isHeader = false, questID = 65, title = "The Defias Brotherhood", level = 18, isComplete = true } end
  return nil
end

local report = ns.BuildDebugReport()
assert(type(report) == "string" and #report > 200, "Expected non-empty debug report")
assert(report:find("Human Mage %(Alliance%) | Lvl 19"), "Report missing player summary")
assert(report:find("Westfall %(mapId=1436%) @ 56.42, 47.62"), "Report missing player location")
assert(report:find("Guide: alliance_westfall_10_20"), "Report missing active guide")
assert(report:find("Step: s001"), "Report missing active step")
assert(report:find("level 19 > maxLevel 18"), "Report missing onlyIf skip reason for grey quest 64")
assert(report:find("Branch: single_incomplete_task"), "Report missing arrow branch")
assert(report:find("Talk to Verna Furlbrow"), "Report missing resolved arrow target")
assert(report:find('q=36 "Westfall Stew"'), "Report missing quest log entry 36")
assert(report:find("in guide: s001%(accept%)"), "Report missing guide cross-reference for quest 36")
assert(report:find("ManualDone keys: s001:99"), "Report missing manualDone keys")

-- Also verify preceding steps section when s001 is completed
state.completed[36] = true
state.completed[151] = true
local reportS2 = ns.BuildDebugReport()
assert(not reportS2:find("Step: s001"), "Expected guide to advance past s001 after completing q=36")
assert(reportS2:find("Preceding Steps"), "Expected preceding steps section when activeIdx > 1")
assert(reportS2:find("s001"), "Expected s001 listed in preceding steps")

-- 13. Verify split-objective vertices in Westfall (Testing the Wells q=92742) AND per-objective arrow handoff
local wellObj1Step, wellObj2Step = nil, nil
for _, st in ipairs(wfGuide.steps) do
  for _, t in ipairs(st.tasks) do
    if t.type == "complete" and t.questId == 92742 then
      if t.objIndex == 1 then wellObj1Step = st end
      if t.objIndex == 2 then wellObj2Step = st end
    end
  end
end
assert(wellObj1Step and wellObj2Step and wellObj1Step.id ~= wellObj2Step.id,
  "Expected Testing the Wells (92742) objectives 1 & 2 split into distinct steps in Westfall")

-- Also verify per-objective arrow handoff via objectiveWaypoints on an unsplit multi-objective complete task
local syntheticMultiObjStep = {
  id = "s_multi_obj",
  title = "Testing the Wells",
  waypoint = { mapId = 1436, x = 0.5662, y = 0.1869 },
  tasks = {
    {
      type = "complete",
      questId = 92742,
      label = "Complete [Testing the Wells]",
      objectives = { "Collect Jansen Stead Water Sample", "Collect Molsen Farm Water Sample" },
      waypoint = { mapId = 1436, x = 0.5662, y = 0.1869, spots = { { 0.5662, 0.1869 }, { 0.4608, 0.3814 } } },
      objectiveWaypoints = {
        { mapId = 1436, x = 0.5662, y = 0.1869 },
        { mapId = 1436, x = 0.4608, y = 0.3814 },
      },
    },
  },
}
state.race = "Gnome"
state.class = "PRIEST"
state.level = 19
state.mapId = 1436
state.x = 0.5273
state.y = 0.1971
state.completed = {}
state.active = { [92742] = true }
state.objectives = {
  [92742] = {
    { text = "0/1 Jansen Stead Water Sample", numFulfilled = 0, numRequired = 1, finished = false },
    { text = "0/1 Molsen Farm Water Sample", numFulfilled = 0, numRequired = 1, finished = false },
  },
}
ForeverGuideCharDB.manualDone = {}

local wellTrace1 = {}
local wellTarget1 = ns.ResolveArrowTarget(wfGuide, syntheticMultiObjStep, wellTrace1)
assert(wellTarget1 and math.abs(wellTarget1.x - 0.5662) < 0.001 and math.abs(wellTarget1.y - 0.1869) < 0.001,
  "Expected Jansen Stead well first, got " .. tostring(wellTarget1 and wellTarget1.x) .. "," .. tostring(wellTarget1 and wellTarget1.y))
assert(wellTarget1.label == "Loot Jansen Stead Water Sample", "Expected effort objective label, got " .. tostring(wellTarget1.label))
assert(wellTrace1.branch == "single_incomplete_task_objective" and wellTrace1.objectiveIndex == 1)

-- Move directly onto Jansen Stead Well and complete objective 1 -> arrow MUST switch to Molsen Farm Well (46.08, 38.14)!
state.x = 0.5662
state.y = 0.1869
state.objectives[92742][1] = { text = "1/1 Jansen Stead Water Sample", numFulfilled = 1, numRequired = 1, finished = true }
local wellTrace2 = {}
local wellTarget2 = ns.ResolveArrowTarget(wfGuide, syntheticMultiObjStep, wellTrace2)
assert(wellTarget2 and math.abs(wellTarget2.x - 0.4608) < 0.001 and math.abs(wellTarget2.y - 0.3814) < 0.001,
  "Expected Molsen Farm well after completing Jansen Stead, got " .. tostring(wellTarget2 and wellTarget2.x) .. "," .. tostring(wellTarget2 and wellTarget2.y))
assert(wellTarget2.label == "Loot Molsen Farm Water Sample", "Expected Molsen Farm effort objective label, got " .. tostring(wellTarget2.label))
assert(wellTrace2.branch == "single_incomplete_task_objective" and wellTrace2.objectiveIndex == 2)

-- Verify Westfall merged Murloc step resolves to "Kill Murlocs" instead of "Captain Sander's Hidden Treasure (+1 merged)"
local wfMurlocStep = nil
for _, st in ipairs(wfGuide.steps) do
  for _, t in ipairs(st.tasks) do
    if t.questId == 136 and t.type == "accept" then wfMurlocStep = st; break end
  end
  if wfMurlocStep then break end
end
assert(wfMurlocStep ~= nil, "Expected Westfall Murloc camp step")
state.level = 14
state.completed = {}
state.active = {}
local murlocArrow = ns.ResolveArrowTarget(wfGuide, wfMurlocStep)
assert(murlocArrow and murlocArrow.label == "Kill Murlocs",
  "Expected 'Kill Murlocs' for Westfall Murloc camp step, got " .. tostring(murlocArrow and murlocArrow.label))

-- 14. Verify onlyIf.skills gating (Engineering Precessive Autocognition Assembly q=92910 in Westfall)
local engAcceptTask = nil
for _, s in ipairs(wfGuide.steps) do
  for _, t in ipairs(s.tasks) do
    if t.questId == 92910 and t.type == "accept" then
      engAcceptTask = t
      break
    end
  end
  if engAcceptTask then break end
end
assert(engAcceptTask ~= nil, "Expected Engineering accept task for q=92910 in Westfall guide")
assert(engAcceptTask.onlyIf and engAcceptTask.onlyIf.skills and engAcceptTask.onlyIf.skills[1].id == 202,
  "Expected q=92910 to be gated by Engineering skill id 202")

state.level = 15
-- Without Engineering -> EvalOnlyIf returns false
local okNoEng, reasonNoEng = ns.EvalOnlyIf(engAcceptTask.onlyIf, engAcceptTask)
assert(okNoEng == false and reasonNoEng and reasonNoEng:find("Engineering 0 < 1"),
  "Expected non-Engineer to skip q=92910, got ok=" .. tostring(okNoEng) .. " reason=" .. tostring(reasonNoEng))

-- With Engineering via GetProfessions/GetProfessionInfo -> EvalOnlyIf returns true
function GetProfessions() return 1, nil, nil, nil, nil end
function GetProfessionInfo(idx)
  if idx == 1 then return "Engineering", 0, 75, 150, 0, 0, 202 end
end
local okEng, _ = ns.EvalOnlyIf(engAcceptTask.onlyIf, engAcceptTask)
assert(okEng == true, "Expected Engineer (via GetProfessions) to pass onlyIf.skills")

-- Classic fallback via GetNumSkillLines/GetSkillLineInfo
GetProfessions = nil
GetProfessionInfo = nil
function GetNumSkillLines() return 2 end
function GetSkillLineInfo(i)
  if i == 1 then return "Professions", true, true, 0 end
  if i == 2 then return "Engineering", false, false, 45 end
end
local okClassicEng = ns.EvalOnlyIf(engAcceptTask.onlyIf, engAcceptTask)
assert(okClassicEng == true, "Expected Engineer (via GetSkillLineInfo) to pass onlyIf.skills")

-- Higher minRank requirement (e.g. Cooking >= 50) fails at rank 45 and passes at rank 50
local cookCond = { skills = { { id = 185, name = "Cooking", minRank = 50 } } }
assert(ns.EvalOnlyIf(cookCond) == false, "Expected Cooking 0 < 50 to fail")
function GetSkillLineInfo(i)
  if i == 1 then return "Professions", true, true, 0 end
  if i == 2 then return "Cooking", false, false, 50 end
end
assert(ns.EvalOnlyIf(cookCond) == true, "Expected Cooking 50 >= 50 to pass")
GetNumSkillLines = nil
GetSkillLineInfo = nil

-- 15. Verify seamless turn-in -> immediate follow-up accept when IsQuestFlaggedCompleted lags
--     or when QUEST_DETAIL / GOSSIP_SHOW / QUEST_GREETING fires before QUEST_TURNED_IN.
state.race = "Human"
state.class = "MAGE"
state.level = 1
state.completed = {}
state.active = { [783] = true }
ForeverGuideCharDB.manualDone = {}
assert(ns.SetActiveGuide("alliance_elwynn_01_12"), "Should switch back to Elwynn guide")
ns.ResetAutoAcceptSession()

-- 15a. QUEST_COMPLETE -> QUEST_TURNED_IN(783) -> immediate QUEST_DETAIL(7) BEFORE state.completed[783] updates
currentNpcGuid = "Creature-0-0-0-0-197-000020"
detailQuestId = 783
detailQuestTitle = "A Threat Within"
questChoiceCount = 0
local prevAccepts = acceptedCount
local prevClosedQuest2 = closedQuestCount
assert(ns.HandleQuestComplete() == true, "Should turn in 783")
assert(ns.HandleQuestTurnedIn(783) == true, "Should handle QUEST_TURNED_IN(783)")
-- NOTE: state.completed[783] is deliberately still nil (WoW API lag)!
detailQuestId = 7
detailQuestTitle = "Kobold Camp Cleanup"
now = now + 0.05
assert(ns.HandleQuestDetail() == true, "Should immediately accept follow-up 7 despite IsQuestFlaggedCompleted lag")
assert(acceptedCount == prevAccepts + 1, "Follow-up 7 must be accepted")
assert(closedQuestCount == prevClosedQuest2, "Dialog must NOT be closed/dropped before accepting follow-up 7")
assert(ns.HandleQuestAccepted(1, 7) == true, "Should record follow-up accept")
state.active[783] = nil
state.completed[783] = true
state.active[7] = true
ns.ResetAutoAcceptSession()

-- 15b. QUEST_COMPLETE -> QUEST_TURNED_IN(783) -> immediate GOSSIP_SHOW with follow-up 7 BEFORE state.completed[783] updates
state.completed = {}
state.active = { [783] = true }
detailQuestId = 783
detailQuestTitle = "A Threat Within"
questChoiceCount = 0
local prevClosedGossip2 = closedGossipCount
assert(ns.HandleQuestComplete() == true and ns.HandleQuestTurnedIn(783) == true)
gossipActiveQuests = {}
gossipQuests = { { questID = 7, title = "Kobold Camp Cleanup" } }
selectedGossipQuestId = nil
now = now + 0.05
assert(ns.HandleGossipShow() == true and selectedGossipQuestId == 7,
  "GOSSIP_SHOW should select follow-up 7 despite IsQuestFlaggedCompleted lag")
assert(closedGossipCount == prevClosedGossip2, "GOSSIP_SHOW must NOT close gossip when follow-up 7 is offered")
ns.ResetAutoAcceptSession()

-- 15c. QUEST_COMPLETE -> QUEST_TURNED_IN(783) -> immediate QUEST_GREETING with follow-up 7 BEFORE state.completed[783] updates
state.completed = {}
state.active = { [783] = true }
detailQuestId = 783
detailQuestTitle = "A Threat Within"
questChoiceCount = 0
prevClosedQuest2 = closedQuestCount
assert(ns.HandleQuestComplete() == true and ns.HandleQuestTurnedIn(783) == true)
greetingActiveQuests = {}
greetingQuests = { { questID = 7, title = "Kobold Camp Cleanup" } }
selectedGreetingIndex = nil
now = now + 0.05
assert(ns.HandleQuestGreeting() == true and selectedGreetingIndex == 1,
  "QUEST_GREETING should select follow-up 7 despite IsQuestFlaggedCompleted lag")
assert(closedQuestCount == prevClosedQuest2, "QUEST_GREETING must NOT close quest frame when follow-up 7 is offered")
ns.ResetAutoAcceptSession()

-- 15d. Reversed event order: QUEST_COMPLETE(783) -> QUEST_DETAIL(7) fires BEFORE QUEST_TURNED_IN(783)
state.completed = {}
state.active = { [783] = true }
detailQuestId = 783
detailQuestTitle = "A Threat Within"
questChoiceCount = 0
prevAccepts = acceptedCount
prevClosedQuest2 = closedQuestCount
assert(ns.HandleQuestComplete() == true, "Should start turn-in of 783")
-- QUEST_TURNED_IN has NOT fired yet; server immediately opens QUEST_DETAIL for follow-up 7
detailQuestId = 7
detailQuestTitle = "Kobold Camp Cleanup"
now = now + 0.05
assert(ns.HandleQuestDetail() == true and acceptedCount == prevAccepts + 1,
  "Should accept follow-up 7 even if QUEST_DETAIL fires before QUEST_TURNED_IN")
assert(closedQuestCount == prevClosedQuest2, "Must NOT drop dialog on reversed event order")
ns.ResetAutoAcceptSession()

-- 15e. Reversed event order with GOSSIP_SHOW firing before QUEST_TURNED_IN(783)
state.completed = {}
state.active = { [783] = true }
detailQuestId = 783
detailQuestTitle = "A Threat Within"
questChoiceCount = 0
prevClosedGossip2 = closedGossipCount
assert(ns.HandleQuestComplete() == true)
gossipActiveQuests = {}
gossipQuests = { { questID = 7, title = "Kobold Camp Cleanup" } }
selectedGossipQuestId = nil
now = now + 0.05
assert(ns.HandleGossipShow() == true and selectedGossipQuestId == 7,
  "GOSSIP_SHOW should select follow-up 7 even before QUEST_TURNED_IN fires")
assert(closedGossipCount == prevClosedGossip2, "Must NOT close gossip before selecting follow-up 7")
ns.ResetAutoAcceptSession()

-- 15f. Manual reward-choice turn-in (numChoices > 1) -> QUEST_TURNED_IN(783) -> immediate QUEST_DETAIL(7) with lag
state.completed = {}
state.active = { [783] = true }
detailQuestId = 783
detailQuestTitle = "A Threat Within"
questChoiceCount = 2
prevAccepts = acceptedCount
assert(ns.HandleQuestComplete() == false, "Multi-reward quest stays open for manual choice")
-- Player manually clicks Complete Quest -> QUEST_TURNED_IN(783) fires (returns false since not auto-pending, but records completion)
assert(ns.HandleQuestTurnedIn(783) == false)
detailQuestId = 7
detailQuestTitle = "Kobold Camp Cleanup"
now = now + 0.05
assert(ns.HandleQuestDetail() == true and acceptedCount == prevAccepts + 1,
  "Follow-up 7 should auto-accept after manual reward choice despite IsQuestFlaggedCompleted lag")
ns.ResetAutoAcceptSession()

-- 15g. Quest scheduled for turn-in in a LATER step is turned in immediately in the same dialog session
-- On s001, quest 33 ("Wolves Across the Border") is accepted; its turnin is in a later step (s003).
state.completed = { [783] = true, [5261] = true }
state.active = {}
currentNpcGuid = "Creature-0-0-0-0-196-000030"
gossipActiveQuests = {}
gossipQuests = { { questID = 33, title = "Wolves Across the Border" } }
selectedGossipQuestId = nil
selectedGossipActiveQuestId = nil
assert(ns.HandleGossipShow() == true and selectedGossipQuestId == 33, "Should select accept 33 on s001")
detailQuestId = 33
detailQuestTitle = "Wolves Across the Border"
assert(ns.HandleQuestDetail() == true and ns.HandleQuestAccepted(1, 33) == true, "Should accept 33")
state.active[33] = true
-- Quest 33 is immediately completable (e.g. player already had items in bags); unrelated 99998 is also complete
gossipActiveQuests = {
  { questID = 99998, title = "Unrelated Turnin", isComplete = true },
  { questID = 33, title = "Wolves Across the Border", isComplete = true },
}
gossipQuests = { { questID = 7, title = "Kobold Camp Cleanup" } }
selectedGossipQuestId = nil
selectedGossipActiveQuestId = nil
now = now + 0.1
assert(ns.HandleGossipShow() == true and selectedGossipActiveQuestId == 33,
  "Should immediately select completable future-step turnin 33 in the same dialog session")
detailQuestId = 33
detailQuestTitle = "Wolves Across the Border"
progressCompletable = true
local prevProg = completedProgressCount
assert(ns.HandleQuestProgress() == true and completedProgressCount == prevProg + 1,
  "QUEST_PROGRESS should advance future-step turnin 33")
questChoiceCount = 0
local prevRewards = #rewardCalls
assert(ns.HandleQuestComplete() == true and #rewardCalls == prevRewards + 1,
  "QUEST_COMPLETE should turn in future-step turnin 33")
assert(ns.HandleQuestTurnedIn(33) == true, "Should record turnin of future-step quest 33")
state.active[33] = nil
state.completed[33] = true
-- Dialog continues to accept remaining quest 7 on s001 instead of closing early
gossipActiveQuests = { { questID = 99998, title = "Unrelated Turnin", isComplete = true } }
selectedGossipQuestId = nil
selectedGossipActiveQuestId = nil
now = now + 0.1
assert(ns.HandleGossipShow() == true and selectedGossipQuestId == 7,
  "Should continue dialog to accept quest 7 after early turnin of 33")
ns.ResetAutoAcceptSession()

-- 15h. Incomplete future-step turnin in QUEST_PROGRESS during an active auto-session must still auto-close
state.completed = { [783] = true, [5261] = true, [33] = true }
state.active = {}
currentNpcGuid = "Creature-0-0-0-0-197-000031"
detailQuestId = 7
detailQuestTitle = "Kobold Camp Cleanup"
assert(ns.HandleQuestDetail() == true and ns.HandleQuestAccepted(1, 7) == true, "Should accept 7")
state.active[7] = true
-- NPC re-opens QUEST_PROGRESS for the just-accepted (incomplete) quest 7
progressCompletable = false
prevClosedQuest2 = closedQuestCount
now = now + 0.1
assert(ns.HandleQuestProgress() == true and closedQuestCount == prevClosedQuest2 + 1,
  "Incomplete future-step turnin in QUEST_PROGRESS should auto-close during active session")
ns.ResetAutoAcceptSession()

-- 16. Verify item-accept status hints, arrow isArea/useItem/task metadata, and optional multi-mob drops
do
  -- 16a. Item-accept task shows "0/1 - <arrowLabel>" when not in bags, and "In bags - use item" when looted
  local wf = ns.guides["alliance_westfall_10_20"]
  assert(wf, "Westfall guide should be loaded")
  local function findStepByTask(guide, qid, ttype)
    for _, st in ipairs(guide.steps) do
      for _, t in ipairs(st.tasks) do
        if t.questId == qid and t.type == ttype then return st end
      end
    end
    return nil
  end
  local s015 = findStepByTask(wf, 136, "accept")
  local s136 = findStepByTask(wf, 136, "turnin")
  assert(s015 and s136, "Expected Captain Sander accept and turnin steps in Westfall guide")

  local mapTaskIdx, mapTask
  for ti, t in ipairs(s015.tasks) do
    if t.questId == 136 and t.type == "accept" then
      mapTaskIdx, mapTask = ti, t
      break
    end
  end
  assert(mapTask and mapTask.optional == true, "Captain Sander's Treasure Map (multi-mob drop) should be optional")

  state.level = 19
  state.faction = "Alliance"
  state.race = "Gnome"
  state.class = "PRIEST"
  state.mapId = 1436
  state.x, state.y = 0.3821, 0.1647
  state.completed = {}
  state.active = { [92744] = true, [38] = true }
  state.objectives = {
    [92744] = { { text = "Longshore Murloc Gill: 5/5", numFulfilled = 5, numRequired = 5, finished = true } },
    [38] = {
      { text = "Stringy Vulture Meat: 0/3", numFulfilled = 0, numRequired = 3, finished = false },
      { text = "Murloc Eye: 3/3", numFulfilled = 3, numRequired = 3, finished = true },
    },
  }
  state.items = {}
  ForeverGuideCharDB.manualDone = {}

  -- Not in bags at Lvl 19 (outleveled Murlocs) -> budget is 0 extra kills
  ForeverGuideCharDB.dropKills = {}
  local budget19 = ns.ComputeDropKillBudget(mapTask, 19)
  local budget16 = ns.ComputeDropKillBudget(mapTask, 16)
  local budget14 = ns.ComputeDropKillBudget(mapTask, 14)
  assert(budget19 == 0, "Expected budget=0 at Lvl 19, got " .. tostring(budget19))
  assert(budget16 and budget16 > 10 and budget14 > budget16,
    string.format("Expected budget to scale down with level (lvl14=%s, lvl16=%s, lvl19=%s)",
      tostring(budget14), tostring(budget16), tostring(budget19)))

  local doneMap, statusMap = ns.EvalTask(wf.id, s015, mapTaskIdx, mapTask)
  assert(not doneMap and statusMap == "0/1 - Kill Murlocs (0 extra)",
    "Expected '0/1 - Kill Murlocs (0 extra)' at Lvl 19, got " .. tostring(statusMap))

  -- At Lvl 16 (on-level), shows (0/N max) and increments on RecordMobKill until hitting cap
  state.level = 16
  local done16, status16 = ns.EvalTask(wf.id, s015, mapTaskIdx, mapTask)
  assert(not done16 and status16 == string.format("0/1 - Kill Murlocs (0/%d max)", budget16),
    "Expected '(0/N max)' at Lvl 16, got " .. tostring(status16))

  -- Make the Murloc camp step active (by keeping Longshore Murloc Gill incomplete) and simulate killing Murloc NPCs
  ForeverGuideCharDB.activeGuideId = wf.id
  for i = 1, #wf.steps do
    if wf.steps[i] == s015 then break end
    for ti, _ in ipairs(wf.steps[i].tasks) do
      ForeverGuideCharDB.manualDone[ns.TaskKey(wf.id, wf.steps[i].id, ti)] = true
    end
  end
  state.objectives[92744][1].finished = false
  state.objectives[38][2].finished = false
  assert(ns.RecordMobKill(999999) == false, "Unrelated NPC kill should not increment dropKills")
  local dropNpcId = mapTask.npcIds[1]
  assert(ns.RecordMobKill(dropNpcId) == true, "Matching Murloc NPC kill should increment dropKills")
  local _, statusAfter1 = ns.EvalTask(wf.id, s015, mapTaskIdx, mapTask)
  assert(statusAfter1 == string.format("0/1 - Kill Murlocs (1/%d max)", budget16),
    "Expected '(1/N max)' after 1 kill, got " .. tostring(statusAfter1))

  -- Reaching budget16 kills auto-completes the drop task with "Cap reached"
  ForeverGuideCharDB.dropKills[ns.TaskKey(wf.id, s015.id, mapTaskIdx)] = budget16
  local doneCap, statusCap = ns.EvalTask(wf.id, s015, mapTaskIdx, mapTask)
  assert(doneCap == true and statusCap == string.format("Cap reached (%d/%d)", budget16, budget16),
    "Expected auto-complete at kill cap, got done=" .. tostring(doneCap) .. " status=" .. tostring(statusCap))

  -- Reset back to Lvl 19, 0 kills, required Murloc tasks done for arrow/auto-advance checks
  state.level = 19
  state.objectives[92744][1].finished = true
  state.objectives[38][2].finished = true
  ForeverGuideCharDB.dropKills = {}
  ForeverGuideCharDB.manualDone = {}

  -- Arrow target for s015 when only mapTask remains -> isArea=true, useItem=false, task=mapTask
  local wpFarm = ns.ResolveArrowTarget(wf, s015)
  assert(wpFarm and wpFarm.isArea == true and wpFarm.useItem == false and wpFarm.task == mapTask,
    "Expected isArea=true, useItem=false, task=mapTask when farming for drop")

  -- In bags -> status is "In bags - use item", arrow sets useItem=true
  state.items[1357] = 1
  local doneInBags, statusInBags = ns.EvalTask(wf.id, s015, mapTaskIdx, mapTask)
  assert(not doneInBags and statusInBags == "In bags - use item",
    "Expected 'In bags - use item' when map is in bags, got " .. tostring(statusInBags))
  local wpUse = ns.ResolveArrowTarget(wf, s015)
  assert(wpUse and wpUse.useItem == true and wpUse.label == "Use Captain Sander's Treasure Map",
    "Expected useItem=true when item is in bags, got " .. tostring(wpUse and wpUse.label))
  state.items = {}

  -- Because q=136 is optional in merged s015, finishing q=92744 and q=38 obj 2 completes s015
  -- AND skips the entire Captain Sander follow-up chain (q=136, 138, 139, 140) when not on those quests
  assert(ns.IsStepComplete(wf.id, s015) == true, "s015 should auto-complete once required Murloc tasks are done")
  assert(ns.IsStepComplete(wf.id, s136) == true, "turnin q=136 should be skipped when player is not on q=136")
  local s138 = findStepByTask(wf, 138, "turnin")
  local s139 = findStepByTask(wf, 139, "turnin")
  local s140 = findStepByTask(wf, 140, "turnin")
  assert(s138 and ns.IsStepComplete(wf.id, s138) == true, "turnin q=138 should be skipped when player is not on q=138")
  assert(s139 and ns.IsStepComplete(wf.id, s139) == true, "turnin q=139 should be skipped when player is not on q=139")
  assert(s140 and ns.IsStepComplete(wf.id, s140) == true, "turnin q=140 should be skipped when player is not on q=140")

  -- If the player DID accept q=136, its turnin step becomes active and its point-target turnin has isArea=false
  state.active[136] = true
  assert(ns.IsStepComplete(wf.id, s136) == false, "turnin q=136 should be active when player is on q=136")
  local wpTurnin = ns.ResolveArrowTarget(wf, s136)
  assert(wpTurnin and wpTurnin.isArea == false and wpTurnin.useItem == false,
    "Point-target turnin should have isArea=false and useItem=false")

  -- And if the player progressed to q=138, its turnin step becomes active
  state.active[138] = true
  assert(ns.IsStepComplete(wf.id, s138) == false, "turnin q=138 should be active when player is on q=138")

  -- 17. Verify standalone cross-zone pickup (Cozy Sleeping Bag q=79008 at Burned-Out Remains)
  local sBag = findStepByTask(wf, 79008, "accept")
  assert(sBag ~= nil, "Expected Cozy Sleeping Bag pickup step (q=79008) in Westfall guide")
  assert(ns.IsStepComplete(wf.id, sBag) == false, "Sleeping bag pickup step should be active before accepting q=79008")
  local wpBag = ns.ResolveArrowTarget(wf, sBag)
  assert(wpBag and wpBag.label == "Interact with Burned-Out Remains",
    "Expected arrow label 'Interact with Burned-Out Remains', got " .. tostring(wpBag and wpBag.label))
  state.active[79008] = true
  assert(ns.IsStepComplete(wf.id, sBag) == true, "Sleeping bag pickup step should complete once q=79008 is accepted")

  -- 18. Verify foreign-zone conditional objective (Humble Beginnings q=399 at Alexston Farmstead)
  local sHumble = findStepByTask(wf, 399, "complete")
  assert(sHumble ~= nil, "Expected Humble Beginnings (q=399) complete step in Westfall guide")
  -- Isolate q=399 if it was merged with a nearby camp task (e.g. q=9 Harvest Watchers)
  for _, t in ipairs(sHumble.tasks) do
    if t.questId and t.questId ~= 399 then
      state.completed[t.questId] = true
    end
  end
  state.active[399] = nil
  state.completed[399] = nil
  state.objectives[399] = nil
  assert(ns.IsStepComplete(wf.id, sHumble) == true, "Humble Beginnings step should be skipped when player is not on q=399")
  state.active[399] = true
  state.objectives[399] = { { text = "A Simple Compass: 0/1", numFulfilled = 0, numRequired = 1, finished = false } }
  assert(ns.IsStepComplete(wf.id, sHumble) == false, "Humble Beginnings step should be active when player has q=399 in log")
  local wpHumble = ns.ResolveArrowTarget(wf, sHumble)
  assert(wpHumble and wpHumble.label == "Loot Alexston's Chest",
    "Expected arrow label 'Loot Alexston's Chest', got " .. tostring(wpHumble and wpHumble.label))
  assert(wpHumble.keepDistance == true and wpHumble.isArea == false,
    "Specific-location loot target should set keepDistance=true and isArea=false")
  state.objectives[399] = { { text = "A Simple Compass: 1/1", numFulfilled = 1, numRequired = 1, finished = true } }
  assert(ns.IsStepComplete(wf.id, sHumble) == true, "Humble Beginnings step should complete once compass is looted")

  -- 19. Verify effort-phrased summary step titles (active header & Next previews) match the arrow
  local function findStepById(guide, id)
    for _, st in ipairs(guide.steps) do
      if st.id == id then return st end
    end
    return nil
  end

  state.level = 14
  state.completed = {}
  state.active = { [92744] = true, [38] = true, [22] = true, [92742] = true, [136] = true }
  state.objectives = {}
  state.items = {}
  ForeverGuideCharDB.manualDone = {}
  ForeverGuideCharDB.dropKills = {}

  local sMurlocs = findStepByTask(wf, 136, "accept")
  assert(sMurlocs and ns.FormatStepTitle(sMurlocs, wf.id) == "Kill Murlocs",
    "Expected 'Kill Murlocs' for Westfall Murloc step summary title, got " .. tostring(sMurlocs and ns.FormatStepTitle(sMurlocs, wf.id)))
  local sGoretusks = findStepByTask(wf, 22, "complete")
  assert(sGoretusks and ns.FormatStepTitle(sGoretusks, wf.id) == "Kill Goretusks",
    "Expected 'Kill Goretusks' for Westfall Goretusk step summary title, got " .. tostring(sGoretusks and ns.FormatStepTitle(sGoretusks, wf.id)))
  local sWell = nil
  for _, st in ipairs(wf.steps) do
    for _, t in ipairs(st.tasks) do
      if t.questId == 92742 and t.type == "complete" and t.objIndex == 2 then sWell = st; break end
    end
    if sWell then break end
  end
  assert(sWell and ns.FormatStepTitle(sWell, wf.id) == "Use Molsen Farm Water Well",
    "Expected 'Use Molsen Farm Water Well' for Westfall well step summary title, got " .. tostring(sWell and ns.FormatStepTitle(sWell, wf.id)))
  local sFootlocker = findStepByTask(wf, 136, "turnin")
  assert(sFootlocker and ns.FormatStepTitle(sFootlocker, wf.id) == "Interact with Captain's Footlocker",
    "Expected object hub summary title to use effort label, got " .. tostring(sFootlocker and ns.FormatStepTitle(sFootlocker, wf.id)))

  -- Dynamic narrowing on Elwynn s002 & 91741 step as tasks complete
  local elw = ns.guides["alliance_elwynn_01_12"]
  local sElwCamp = findStepById(elw, "s002")
  local sElwBook = findStepByTask(elw, 91741, "accept")
  assert(sElwCamp and sElwBook, "Expected Elwynn s002 and Nibbled-On Book (91741) step")
  state.level = 2
  state.completed = {}
  state.active = { [7] = true, [33] = true }
  state.items = {}
  assert(ns.FormatStepTitle(sElwCamp, elw.id) == "Kill Kobold Vermin & Wolves",
    "Expected 'Kill Kobold Vermin & Wolves' for Elwynn s002, got " .. tostring(ns.FormatStepTitle(sElwCamp, elw.id)))
  state.completed[7] = true
  assert(ns.FormatStepTitle(sElwCamp, elw.id) == "Kill Wolves",
    "Expected 'Kill Wolves' after finishing Kobold Vermin, got " .. tostring(ns.FormatStepTitle(sElwCamp, elw.id)))
  state.completed[33] = true
  assert(ns.FormatStepTitle(sElwBook, elw.id) == "Kill Kobolds",
    "Expected 'Kill Kobolds' for Nibbled-On Book step, got " .. tostring(ns.FormatStepTitle(sElwBook, elw.id)))
  state.items[247834] = 1
  assert(ns.FormatStepTitle(sElwBook, elw.id) == "Use Nibbled-On Book",
    "Expected 'Use Nibbled-On Book' once item is in bags, got " .. tostring(ns.FormatStepTitle(sElwBook, elw.id)))
  state.items = {}

  -- Family-collapsing dynamic narrowing (Kill Kobold Vermin + Kill Wolves + Kill Kobolds -> Kill Wolves & Kobolds)
  local syntheticFamilyStep = {
    id = "s_family_narrow",
    title = "Nibbled-On Book (+2 merged)",
    tasks = {
      { type = "complete", questId = 7, label = "Kill Kobold Vermin" },
      { type = "complete", questId = 33, label = "Collect Tough Wolf Meat", arrowLabel = "Kill Wolves" },
      { type = "accept", questId = 91741, label = "Loot & use [Nibbled-On Book]", arrowLabel = "Kill Kobolds", itemId = 247834, optional = true },
    },
  }
  state.completed = {}
  state.active = { [7] = true, [33] = true }
  state.items = {}
  assert(ns.FormatStepTitle(syntheticFamilyStep, "synthetic_family") == "Kill Wolves & Kobolds",
    "Expected family-collapsed 'Kill Wolves & Kobolds', got " .. tostring(ns.FormatStepTitle(syntheticFamilyStep, "synthetic_family")))
  state.completed[7] = true
  state.completed[33] = true
  assert(ns.FormatStepTitle(syntheticFamilyStep, "synthetic_family") == "Kill Kobolds",
    "Expected 'Kill Kobolds' after finishing Wolves & Vermin, got " .. tostring(ns.FormatStepTitle(syntheticFamilyStep, "synthetic_family")))
  state.items[247834] = 1
  assert(ns.FormatStepTitle(syntheticFamilyStep, "synthetic_family") == "Use Nibbled-On Book",
    "Expected 'Use Nibbled-On Book' once item is in bags, got " .. tostring(ns.FormatStepTitle(syntheticFamilyStep, "synthetic_family")))
  state.items = {}

  -- Static dungeon/special titles remain intact
  local dm = ns.guides["alliance_dungeon_the_deadmines"]
  local function findStepByTitle(guide, title)
    for _, st in ipairs(guide.steps) do
      if st.title == title then return st end
    end
    return nil
  end
  assert(ns.FormatStepTitle(findStepByTitle(dm, "Prep Hub: Shoni the Shilent"), dm.id) == "Prep Hub: Shoni the Shilent")
  assert(ns.FormatStepTitle(findStepByTitle(dm, "Train Class Skills (Optional)"), dm.id) == "Train Class Skills (Optional)")
  assert(ns.FormatStepTitle(findStepByTitle(dm, "Prereq: The Defias Brotherhood"), dm.id) == "Kill Defias Messenger")
  assert(ns.FormatStepTitle(findStepByTitle(dm, "Run The Deadmines"), dm.id) == "Run The Deadmines")
  assert(ns.FormatStepTitle(findStepByTitle(dm, "Turn-in: Gryan Stoutmantle"), dm.id) == "Turn-in: Gryan Stoutmantle")
end

-- 20. Verify merged-camp multi-objective arrow resolution, label alignment, and keepDistance for specific-location loot
do
  local syntheticMergedStep = {
    id = "s_merged_felix",
    title = "The Troll Cave (+1 merged)",
    waypoint = {
      mapId = 1426,
      x = 0.2613,
      y = 0.7950,
      spots = { { 0.2613, 0.7950 }, { 0.2333, 0.7845 }, { 0.2088, 0.7607 } },
    },
    tasks = {
      {
        type = "complete",
        questId = 3361,
        label = "Complete [A Refugee's Quandary]",
        arrowLabel = "Loot Felix's Box (+2)",
        objectives = { "Collect Felix's Box", "Collect Felix's Chest", "Collect Felix's Bucket of Bolts" },
        objectiveArrowLabels = { "Loot Felix's Box", "Loot Felix's Chest", "Loot Felix's Bucket of Bolts" },
        waypoint = {
          mapId = 1426,
          x = 0.2333,
          y = 0.7845,
          spots = { { 0.2333, 0.7845 }, { 0.2633, 0.7928 }, { 0.2088, 0.7607 } },
        },
        objectiveWaypoints = {
          { mapId = 1426, x = 0.2088, y = 0.7607 },
          { mapId = 1426, x = 0.2278, y = 0.8000 },
          { mapId = 1426, x = 0.2633, y = 0.7928 },
        },
      },
      {
        type = "complete",
        questId = 182,
        label = "Kill Frostmane Troll Whelp",
        npcIds = { 706 },
        waypoint = {
          mapId = 1426,
          x = 0.2630,
          y = 0.7960,
          spots = { { 0.2630, 0.7960 }, { 0.2550, 0.7900 } },
        },
      },
    },
  }
  local syntheticGuide = { id = "synthetic_dun_morogh", steps = { syntheticMergedStep } }

  state.level = 4
  state.completed = {}
  state.active = { [3361] = true, [182] = true }
  state.objectives = {
    [3361] = {
      { text = "0/1 Felix's Box", numFulfilled = 0, numRequired = 1, finished = false },
      { text = "0/1 Felix's Chest", numFulfilled = 0, numRequired = 1, finished = false },
      { text = "1/1 Felix's Bucket of Bolts", numFulfilled = 1, numRequired = 1, finished = true },
    },
    [182] = {
      { text = "1/14 Frostmane Troll Whelp slain", numFulfilled = 1, numRequired = 14, finished = false },
    },
  }
  state.mapId = 1426
  state.x = 0.2629
  state.y = 0.7917

  -- Standing near Troll Whelps after looting Bucket of Bolts:
  -- Arrow must target Troll Whelps (NOT label it "Loot Felix's Box")!
  local tr1 = {}
  local t1 = ns.ResolveArrowTarget(syntheticGuide, syntheticMergedStep, tr1)
  assert(tr1.branch == "merged_camp_nearest_objective", "Expected merged_camp_nearest_objective, got " .. tostring(tr1.branch))
  assert(t1 and math.abs(t1.x - 0.2630) < 0.001 and math.abs(t1.y - 0.7960) < 0.001,
    "Expected Troll Whelp camp when standing right next to it")
  assert(t1.label == "Kill Frostmane Troll Whelp (+1)",
    "Expected aligned label 'Kill Frostmane Troll Whelp (+1)', got " .. tostring(t1.label))
  assert(t1.isArea == true and t1.keepDistance == false, "Mob kill camp should be isArea=true, keepDistance=false")

  -- Walking west near Felix's Chest -> arrow switches to Felix's Chest with keepDistance=true!
  state.x = 0.2280
  state.y = 0.7995
  local tr2 = {}
  local t2 = ns.ResolveArrowTarget(syntheticGuide, syntheticMergedStep, tr2)
  assert(t2 and math.abs(t2.x - 0.2278) < 0.001 and math.abs(t2.y - 0.8000) < 0.001,
    "Expected Felix's Chest when closest")
  assert(t2.label == "Loot Felix's Chest (+1)",
    "Expected 'Loot Felix's Chest (+1)', got " .. tostring(t2.label))
  assert(t2.keepDistance == true and t2.isArea == false,
    "Specific-location loot item must have keepDistance=true and isArea=false")

  -- Complete Troll Whelps + Felix's Chest -> single remaining objective Felix's Box also has keepDistance=true
  state.completed[182] = true
  state.objectives[3361][2].finished = true
  local tr3 = {}
  local t3 = ns.ResolveArrowTarget(syntheticGuide, syntheticMergedStep, tr3)
  assert(t3 and math.abs(t3.x - 0.2088) < 0.001 and math.abs(t3.y - 0.7607) < 0.001,
    "Expected Felix's Box as last remaining objective")
  assert(t3.label == "Loot Felix's Box", "Expected 'Loot Felix's Box', got " .. tostring(t3.label))
  assert(t3.keepDistance == true and t3.isArea == false,
    "Single remaining specific-location loot item must have keepDistance=true and isArea=false")
end

-- 21. Compound "Kill A & B" labels must not lose B when merged with "Kill A",
-- and point-NPC "Talk to ..." complete tasks must resolve with isArea=false.
do
  local mergedBoarBearStep = {
    id = "s_boars_bears",
    title = "Beer Basted Boar Ribs (+1 merged)",
    waypoint = { mapId = 1426, x = 0.4258, y = 0.6124 },
    tasks = {
      {
        type = "complete",
        questId = 317,
        label = "Complete [Stocking Jetsteam]",
        arrowLabel = "Kill Boars & Bears",
        waypoint = { mapId = 1426, x = 0.4257, y = 0.6124 },
      },
      {
        type = "complete",
        questId = 384,
        objIndex = 1,
        label = "Collect Crag Boar Rib",
        arrowLabel = "Kill Boars",
        waypoint = { mapId = 1426, x = 0.4545, y = 0.6200 },
      },
    },
  }
  assert(ns.FormatStepTitle(mergedBoarBearStep) == "Kill Boars & Bears",
    "Expected 'Kill Boars & Bears' when merging 'Kill Boars & Bears' + 'Kill Boars', got " .. tostring(ns.FormatStepTitle(mergedBoarBearStep)))

  local specificBoarBear = ns.FormatArrowStepLabel({
    { type = "complete", questId = 317, arrowLabel = "Kill Young Boar & Bears" },
    { type = "complete", questId = 384, arrowLabel = "Kill Boars" },
  })
  assert(specificBoarBear == "Kill Bears & Boars" or specificBoarBear == "Kill Boars & Bears",
    "Expected Bears + Boars preserved after collapsing Young Boar into Boars, got " .. tostring(specificBoarBear))

  local talkCombined = ns.FormatArrowStepLabel({
    { type = "complete", questId = 99141, objIndex = 1, arrowLabel = "Talk to Gordo" },
    { type = "complete", questId = 99141, objIndex = 2, arrowLabel = "Talk to Dillinger" },
  })
  assert(talkCombined == "Talk to Gordo & Dillinger",
    "Expected 'Talk to Gordo & Dillinger', got " .. tostring(talkCombined))

  local talkStep = {
    id = "s_talk_npc",
    title = "Patience",
    waypoint = { mapId = 1420, x = 0.58, y = 0.52 },
    tasks = {
      {
        type = "complete",
        questId = 99141,
        objIndex = 1,
        label = "Collect Dillinger's Report",
        arrowLabel = "Talk to Deathguard Dillinger",
        waypoint = { mapId = 1420, x = 0.58, y = 0.52 },
      },
    },
  }
  local talkGuide = { id = "synthetic_talk", steps = { talkStep } }
  state.completed = {}
  state.active = { [99141] = true }
  state.objectives = { [99141] = { { text = "0/1 Dillinger's Report", numFulfilled = 0, numRequired = 1, finished = false } } }
  local talkTarget = ns.ResolveArrowTarget(talkGuide, talkStep)
  assert(talkTarget and talkTarget.label == "Talk to Deathguard Dillinger",
    "Expected 'Talk to Deathguard Dillinger', got " .. tostring(talkTarget and talkTarget.label))
  assert(talkTarget.isArea == false and talkTarget.keepDistance == false,
    "Point-NPC 'Talk to ...' complete task must have isArea=false and keepDistance=false")

  -- Verify compiled Dun Morogh guide no longer tells the player to "Kill Innkeeper Belm"
  -- and keeps "Kill Boars & Bears" on the merged Stocking Jetsteam + Crag Boar Rib step.
  assert(loadfile("addon/Guides/alliance_gnome_warlock_01_15_p1_dun_morogh.lua"))("ForeverGuide", ns)
  local dmGuide = ns.guides["alliance_gnome_warlock_01_15_p1_dun_morogh"]
  assert(dmGuide, "Missing compiled alliance_gnome_warlock_01_15_p1_dun_morogh guide")
  local foundRhapsodyBuy = false
  local foundBoarBearStep = false
  for _, st in ipairs(dmGuide.steps) do
    for _, tk in ipairs(st.tasks) do
      assert(tk.arrowLabel ~= "Kill Innkeeper Belm", "Found forbidden 'Kill Innkeeper Belm' in " .. tostring(st.id))
      if tk.type == "item" and tk.itemId == 2894 then
        foundRhapsodyBuy = true
        assert(tk.vendorNpcId == 1247 and tk.vendorName == "Innkeeper Belm",
          "Expected Rhapsody Malt vendor to be Innkeeper Belm (1247)")
        assert(ns.FormatArrowTaskLabel(tk) == "Buy from Innkeeper Belm",
          "Expected 'Buy from Innkeeper Belm', got " .. tostring(ns.FormatArrowTaskLabel(tk)))
      end
    end
    local has317, has384 = false, false
    for _, tk in ipairs(st.tasks) do
      if tk.type == "complete" and tk.questId == 317 then has317 = true end
      if tk.type == "complete" and tk.questId == 384 then has384 = true end
    end
    if has317 and has384 then
      foundBoarBearStep = true
      local stTitle = ns.FormatStepTitle(st)
      assert(stTitle:find("Boars", 1, true) and stTitle:find("Bears", 1, true),
        "Expected merged 317+384 step title to keep both Boars and Bears, got " .. tostring(stTitle))
    end
  end
  assert(foundRhapsodyBuy, "Expected Rhapsody Malt (2894) vendor buy task in Dun Morogh guide")
  assert(foundBoarBearStep, "Expected merged 317+384 step in Dun Morogh guide")

  -- 28. Step transition chat notes (`noteOnComplete`) + Debug report note output + deferred split notes
  local deferredSplitCount = 0
  local dmTreacherousSteps = 0
  for _, g in pairs(ns.guides) do
    local splitStepsByQuest = {}
    for si, st in ipairs(g.steps or {}) do
      for _, tk in ipairs(st.tasks or {}) do
        if tk.type == "complete" and tk.questId and tk.objIndex then
          local qlist = splitStepsByQuest[tk.questId]
          if not qlist then
            qlist = {}
            splitStepsByQuest[tk.questId] = qlist
          end
          if qlist[#qlist] ~= si then
            qlist[#qlist + 1] = si
          end
        end
      end
    end
    if g.id == dmGuide.id and splitStepsByQuest[99162] then
      dmTreacherousSteps = #splitStepsByQuest[99162]
    end
    for _, sidxs in pairs(splitStepsByQuest) do
      if #sidxs >= 2 then
        for p = 1, #sidxs - 1 do
          local st = g.steps[sidxs[p]]
          local gap = sidxs[p + 1] - sidxs[p]
          if gap > 3 and st.note and st.note:find("collected later on the route", 1, true) then
            assert(st.noteOnComplete == true,
              "Expected noteOnComplete=true on deferred split step " .. tostring(g.id) .. ":" .. tostring(st.id))
            deferredSplitCount = deferredSplitCount + 1
          end
        end
      end
    end
  end
  assert(deferredSplitCount >= 1, "Expected at least one deferred split note across compiled guides")
  assert(dmTreacherousSteps == 3,
    "Expected all 3 split steps for Treacherous Cold (99162) in Dun Morogh guide, got " .. tostring(dmTreacherousSteps))

  -- Pure transition note engine behavior
  local noteGuide = {
    id = "synthetic_notes",
    title = "Synthetic Notes",
    faction = "Alliance",
    minLevel = 1,
    maxLevel = 10,
    steps = {
      {
        id = "s001",
        title = "Partial Camp",
        note = "Only 1/3 for [Treacherous Cold] here — remaining 2 collected later on the route.",
        noteOnComplete = true,
        tasks = {
          { type = "complete", questId = 99162, objIndex = 3, label = "Collect Coalbeard's Rifle" },
        },
      },
      {
        id = "s002",
        title = "Pre-Step Only Note",
        note = "Die to nearby mobs and resurrect at Spirit Healer.",
        tasks = {
          { type = "accept", questId = 99163, label = "Accept [Next Quest]" },
        },
      },
      {
        id = "s003",
        title = "Skippable Timed Hub",
        note = "Timed: [Fast Run] (5 min) — complete promptly after accepting.",
        noteOnComplete = true,
        tasks = {
          { type = "accept", questId = 99164, label = "Accept [Fast Run]" },
        },
      },
      {
        id = "s004",
        title = "Final Split Step",
        note = "2/3 for [Treacherous Cold] here — final objective is in Loch Modan.",
        noteOnComplete = true,
        tasks = {
          { type = "complete", questId = 99162, objIndex = 1, label = "Collect Stoneanvil's Rifle" },
        },
      },
    },
  }
  ns.RegisterGuide(noteGuide)
  ForeverGuideCharDB.activeGuideId = noteGuide.id
  ForeverGuideCharDB.manualDone = {}
  state.completed = {}
  state.active = { [99162] = true }
  state.objectives = {
    [99162] = {
      { text = "0/1 Stoneanvil's Rifle", numFulfilled = 0, numRequired = 1, finished = false },
      { text = "0/1 Sunhammer's Rifle", numFulfilled = 0, numRequired = 1, finished = false },
      { text = "0/1 Coalbeard's Rifle", numFulfilled = 0, numRequired = 1, finished = false },
    },
  }

  -- Debug report surfaces active step note
  local noteDbg = ns.BuildDebugReport()
  assert(noteDbg:find('Step Note: "Only 1/3 for [Treacherous Cold]', 1, true),
    "Expected Step Note in Debug report")
  assert(noteDbg:find("[noteOnComplete]", 1, true),
    "Expected [noteOnComplete] marker in Debug report")

  -- Initial render & staying on same step do NOT emit chat note
  ns.ResetStepTransitionNoteState()
  assert(ns.ConsumeStepTransitionNote(noteGuide, noteGuide.steps[1]) == nil,
    "Initial render must not emit transition note")
  assert(ns.ConsumeStepTransitionNote(noteGuide, noteGuide.steps[1]) == nil,
    "Staying on same step must not emit transition note")

  -- Completing s001 naturally emits its note ONCE when advancing to s002
  state.objectives[99162][3].finished = true
  local emitted1 = ns.ConsumeStepTransitionNote(noteGuide, noteGuide.steps[2])
  assert(emitted1 == noteGuide.steps[1].note,
    "Expected s001 note on natural completion transition, got " .. tostring(emitted1))
  -- Never double-emits if re-evaluated after moving back/forth
  assert(ns.ConsumeStepTransitionNote(noteGuide, noteGuide.steps[1]) == nil)
  assert(ns.ConsumeStepTransitionNote(noteGuide, noteGuide.steps[2]) == nil,
    "Must not re-emit already announced transition note")

  -- Completing s002 (note without noteOnComplete=true) must NOT emit
  state.active[99163] = true
  assert(ns.ConsumeStepTransitionNote(noteGuide, noteGuide.steps[3]) == nil,
    "Pre-step note without noteOnComplete must not echo on completion")

  -- Manually skipping s003 via ns.SkipStep must NOT emit
  ns.SkipStep(noteGuide.id, noteGuide.steps[3])
  assert(ns.ConsumeStepTransitionNote(noteGuide, noteGuide.steps[4]) == nil,
    "Manually skipped step must not echo transition note")

  -- Completing the final step (activeStep == nil) DOES emit noteOnComplete
  state.objectives[99162][1].finished = true
  local emittedFinal = ns.ConsumeStepTransitionNote(noteGuide, nil)
  assert(emittedFinal == noteGuide.steps[4].note,
    "Expected final step's noteOnComplete on guide completion transition, got " .. tostring(emittedFinal))

  -- Switching guides resets tracking without emitting the previous guide's note
  ns.ResetStepTransitionNoteState()
  assert(ns.ConsumeStepTransitionNote(noteGuide, noteGuide.steps[1]) == nil)
  assert(ns.ConsumeStepTransitionNote(dmGuide, dmGuide.steps[1]) == nil,
    "Switching guides must not emit previous guide's step note")
end

-- ---------------------------------------------------------------------------
-- 13. Repeatable parent_quest helpers (Bitter Rivals / Thunder Ale + pre-camp summon)
-- ---------------------------------------------------------------------------
do
  local helperGuide = {
    schemaVersion = 1,
    id = "test_parent_helpers",
    title = "Parent Helpers Test",
    faction = "Alliance",
    minLevel = 1,
    maxLevel = 20,
    meta = { gameBuild = "1.60.1", compiledAt = "2027-01-01T00:00:00Z" },
    steps = {
      {
        id = "s001",
        title = "Hub: Kharanos",
        waypoint = { mapId = 1426, x = 0.4701, y = 0.5215 },
        tasks = {
          {
            type = "item",
            itemId = 2686,
            count = 1,
            questId = 308,
            parentQuestId = 310,
            vendorNpcId = 1247,
            vendorName = "Innkeeper Belm",
            label = "Buy 1x [Thunder Ale] from Innkeeper Belm",
            waypoint = { mapId = 1426, x = 0.4738, y = 0.5252 },
            onlyIf = { maxLevel = 13, questsActive = { 310 } },
          },
          {
            type = "turnin",
            questId = 308,
            parentQuestId = 310,
            repeatable = true,
            npcId = 1373,
            npcName = "Jarven Thunderbrew",
            label = "Turn in [Distracting Jarven]",
            waypoint = { mapId = 1426, x = 0.4765, y = 0.5266 },
            onlyIf = { maxLevel = 13, questsActive = { 310 } },
          },
          {
            type = "turnin",
            questId = 310,
            objectId = 270,
            arrowLabel = "Interact with Unguarded Thunder Ale Barrel",
            label = "Turn in [Bitter Rivals]",
            waypoint = { mapId = 1426, x = 0.4772, y = 0.5270 },
            onlyIf = { maxLevel = 13 },
          },
          {
            type = "turnin",
            questId = 412,
            npcId = 1269,
            npcName = "Razzle Sprysprocket",
            label = "Turn in [Operation Recombobulation]",
            waypoint = { mapId = 1426, x = 0.4585, y = 0.4937 },
            onlyIf = { maxLevel = 16 },
          },
        },
      },
      {
        id = "s002",
        title = "Bride of the Embalmer",
        waypoint = { mapId = 1431, x = 0.2882, y = 0.3091 },
        tasks = {
          {
            type = "turnin",
            questId = 254,
            parentQuestId = 253,
            parentStage = "complete",
            repeatable = true,
            objectId = 51708,
            arrowLabel = "Interact with Eliza's Grave Dirt",
            label = "Interact with Eliza's Grave Dirt",
            waypoint = { mapId = 1431, x = 0.2887, y = 0.3075 },
            onlyIf = { maxLevel = 38, questsActive = { 253 } },
          },
          {
            type = "complete",
            questId = 253,
            label = "Collect The Embalmer's Heart",
            arrowLabel = "Kill Eliza",
            waypoint = { mapId = 1431, x = 0.2882, y = 0.3091 },
            onlyIf = { maxLevel = 38 },
          },
        },
      },
    },
  }
  ns.RegisterGuide(helperGuide)
  ForeverGuideCharDB.activeGuideId = helperGuide.id
  ForeverGuideCharDB.manualDone = {}
  ns.ClearRecentlyCompletedQuests()
  ns.ClearRepeatableTurnedIn()

  -- Stand right next to the Barrel (9 yd) in the basement, with 0 Thunder Ale
  state.level = 9
  state.mapId = 1426
  state.x, state.y = 0.4777, 0.5244
  state.active = { [310] = true, [412] = true }
  state.complete = { [310] = true, [412] = true }
  state.completed = {}
  state.items = { [2686] = 0 }

  -- 1. Must point upstairs to Innkeeper Belm first despite Barrel (9 yd) and Jarven (10 yd) being closer
  local tgt1 = ns.ResolveArrowTarget(helperGuide, helperGuide.steps[1])
  assert(tgt1 and tgt1.label == "Buy from Innkeeper Belm",
    "Expected arrow to point to Innkeeper Belm first, got: " .. tostring(tgt1 and tgt1.label))

  -- AutoAccept must NOT select repeatable q=308 from gossip available quests before buying Thunder Ale
  local selectedAvail = nil
  C_GossipInfo.GetActiveQuests = function() return {} end
  C_GossipInfo.GetAvailableQuests = function()
    return { { questID = 308, title = "Distracting Jarven" } }
  end
  C_GossipInfo.SelectAvailableQuest = function(qid) selectedAvail = qid end
  assert(ns.HandleGossipShow() == false and selectedAvail == nil,
    "Must not auto-select repeatable q=308 while Thunder Ale is still 0/1")

  -- 2. Buy 1x Thunder Ale -> arrow switches to Jarven Thunderbrew (not Barrel), and gossip auto-selects q=308
  state.items[2686] = 1
  local tgt2 = ns.ResolveArrowTarget(helperGuide, helperGuide.steps[1])
  assert(tgt2 and tgt2.label == "Turn in to Jarven Thunderbrew",
    "Expected arrow to switch to Jarven Thunderbrew after buying Thunder Ale, got: " .. tostring(tgt2 and tgt2.label))
  assert(ns.HandleGossipShow() == true and selectedAvail == 308,
    "Expected gossip to auto-select repeatable q=308 once Thunder Ale is in bags")

  -- 3. Turn in q=308 (consumes Thunder Ale -> 0; repeatable stays unflagged; ResetAutoAcceptSession runs)
  ns.HandleQuestTurnedIn(308)
  state.items[2686] = 0
  ns.ResetAutoAcceptSession()
  local doneBuy = ns.EvalTask(helperGuide.id, helperGuide.steps[1], 1, helperGuide.steps[1].tasks[1])
  local doneJarven = ns.EvalTask(helperGuide.id, helperGuide.steps[1], 2, helperGuide.steps[1].tasks[2])
  assert(doneBuy == true, "Buy Thunder Ale must stay complete after turning in q=308")
  assert(doneJarven == true, "Distracting Jarven must stay complete after turning in q=308")
  local tgt3 = ns.ResolveArrowTarget(helperGuide, helperGuide.steps[1])
  assert(tgt3 and tgt3.label == "Interact with Unguarded Thunder Ale Barrel",
    "Expected arrow to switch to Unguarded Thunder Ale Barrel after distracting Jarven, got: " .. tostring(tgt3 and tgt3.label))

  -- 4. Turn in Bitter Rivals + Razzle, then simulate /reload (ClearRepeatableTurnedIn)
  state.completed[310] = true
  state.active[310] = nil
  state.completed[412] = true
  state.active[412] = nil
  ns.ClearRepeatableTurnedIn()
  assert(ns.IsStepComplete(helperGuide.id, helperGuide.steps[1]) == true,
    "Step 1 must remain complete after turning in Bitter Rivals and reloading")

  -- 5. Over-level character (Lvl 15 > maxLevel 13) with q=310 still in quest log keeps helper tasks active
  state.level = 15
  state.completed[310] = nil
  state.active[310] = true
  local okBuy = ns.EvalOnlyIf(helperGuide.steps[1].tasks[1].onlyIf, helperGuide.steps[1].tasks[1])
  local okJarven = ns.EvalOnlyIf(helperGuide.steps[1].tasks[2].onlyIf, helperGuide.steps[1].tasks[2])
  assert(okBuy == true and okJarven == true,
    "Over-level player with parent quest 310 in log must keep helper tasks active")

  -- 6. Pre-camp summon helper (parentStage = 'complete'): points to grave first, auto-completes if parent completes
  local prevIsComplete = C_QuestLog.IsComplete
  C_QuestLog.IsComplete = function(q) return state.complete[q] == true end
  state.level = 25
  state.completed[310] = true
  state.active[310] = nil
  state.active[253] = true
  state.complete[253] = false
  state.mapId = 1431
  state.x, state.y = 0.2882, 0.3091
  local tgtGrave = ns.ResolveArrowTarget(helperGuide, helperGuide.steps[2])
  assert(tgtGrave and tgtGrave.label == "Interact with Eliza's Grave Dirt",
    "Expected pre-camp summon helper before Kill Eliza, got: " .. tostring(tgtGrave and tgtGrave.label))
  -- If another player spawned Eliza and player finishes q=253 directly, helper q=254 auto-satisfies
  state.complete[253] = true
  assert(ns.IsStepComplete(helperGuide.id, helperGuide.steps[2]) == true,
    "Pre-camp summon helper must auto-satisfy when parent quest becomes complete")
  C_QuestLog.IsComplete = prevIsComplete

  -- 7. Compiled Dun Morogh guide includes Buy Thunder Ale & Turn in Distracting Jarven before Bitter Rivals
  local dmGuideRef = assert(ns.guides["alliance_gnome_warlock_01_15_p1_dun_morogh"])
  local foundBuyAle, foundJarven = false, false
  for _, st in ipairs(dmGuideRef.steps) do
    for _, tk in ipairs(st.tasks) do
      if tk.type == "item" and tk.itemId == 2686 and tk.parentQuestId == 310 then
        foundBuyAle = true
      elseif tk.type == "turnin" and tk.questId == 308 and tk.parentQuestId == 310 and tk.repeatable then
        foundJarven = true
      end
    end
  end
  assert(foundBuyAle, "Compiled Dun Morogh guide must include Buy Thunder Ale helper task for q=310")
  assert(foundJarven, "Compiled Dun Morogh guide must include Turn in Distracting Jarven helper task for q=310")
  ns.ClearRepeatableTurnedIn()
end

-- 24. Same-quest complete+turnin ordering, hub talk NPC targeting, divergent single-objective
-- sublines (e.g. Camping 101: Herbalism), and cross-map profession quest placement.
do
  local reynaStep = {
    id = "s_reyna_hub",
    title = "Hub: Gryth Thurden",
    waypoint = { mapId = 1455, x = 0.5550, y = 0.4774 },
    tasks = {
      {
        type = "turnin",
        questId = 6388,
        label = "Turn in [Gryth Thurden]",
        npcId = 1573,
        npcName = "Gryth Thurden",
        waypoint = { mapId = 1455, x = 0.5550, y = 0.4774 },
      },
      {
        type = "complete",
        questId = 96055,
        label = "Talk to Reyna Stonebranch",
        npcIds = { 5137 },
        onlyIf = { questsActive = { 96055 } },
        waypoint = { mapId = 1455, x = 0.5590, y = 0.5913 },
      },
      {
        type = "turnin",
        questId = 96055,
        label = "Turn in [Camping 101: Herbalism]",
        npcId = 5137,
        npcName = "Reyna Stonebranch",
        onlyIf = { questsActive = { 96055 } },
        waypoint = { mapId = 1455, x = 0.5590, y = 0.5913 },
      },
    },
  }
  local reynaGuide = { id = "synthetic_reyna", steps = { reynaStep } }

  state.level = 12
  state.mapId = 1455
  state.x, state.y = 0.5550, 0.4774
  state.completed = {}
  state.active = { [6388] = true, [96055] = true }
  state.objectives = {
    [96055] = {
      { text = "Raise your herbalism skill to 20", numFulfilled = 1, numRequired = 1, finished = false },
    },
  }

  -- 1. With both Gryth Thurden turnin and Reyna talk+turnin incomplete, hub_nearest_npc picks Gryth first
  local trHub = {}
  local tgtHub = ns.ResolveArrowTarget(reynaGuide, reynaStep, trHub)
  assert(trHub.branch == "hub_nearest_npc", "Expected hub_nearest_npc when hub includes point-NPC talk, got " .. tostring(trHub.branch))
  assert(tgtHub and tgtHub.label == "Turn in to Gryth Thurden",
    "Expected nearest NPC Gryth Thurden first, got " .. tostring(tgtHub and tgtHub.label))

  -- 2. Once Gryth is turned in, complete(96055) blocks turnin(96055), so arrow points directly to Reyna (NOT step.waypoint!)
  state.completed[6388] = true
  state.active[6388] = nil
  local trReyna = {}
  local tgtReyna = ns.ResolveArrowTarget(reynaGuide, reynaStep, trReyna)
  assert(trReyna.branch == "single_incomplete_task",
    "Expected single_incomplete_task for Reyna talk blocking turnin, got " .. tostring(trReyna.branch))
  assert(tgtReyna and tgtReyna.mapId == 1455 and math.abs(tgtReyna.x - 0.5590) < 0.001 and math.abs(tgtReyna.y - 0.5913) < 0.001,
    "Arrow must point to Reyna Stonebranch's coords, not Gryth Thurden's step.waypoint")
  assert(tgtReyna.label == "Talk to Reyna Stonebranch",
    "Expected clean 'Talk to Reyna Stonebranch' label without (+1), got " .. tostring(tgtReyna.label))
  assert(tgtReyna.isArea == false, "Point-NPC talk must have isArea=false")

  -- 3. Unfinished 1/1 skill objective must NOT show misleading "1/1" status, and MUST show live subline text
  local done96055, status96055 = ns.EvalTask(reynaGuide.id, reynaStep, 2, reynaStep.tasks[2])
  assert(done96055 == false and status96055 == nil,
    "Unfinished 1/1 objective must suppress misleading '1/1' status, got " .. tostring(status96055))
  local subs96055 = ns.GetTaskSublines(reynaStep.tasks[2], false, false)
  assert(subs96055 and #subs96055 == 1 and subs96055[1].text == "Raise your herbalism skill to 20",
    "Divergent single live objective must surface as subline")

  -- 4. Verify recompiled Dun Morogh & Ironforge parts place q=96055 on matching maps (accept in 1426, complete+turnin in 1455)
  assert(loadfile("addon/Guides/alliance_gnome_warlock_01_15_p3_ironforge.lua"))("ForeverGuide", ns)
  local dmGuide = assert(ns.guides["alliance_gnome_warlock_01_15_p1_dun_morogh"])
  local ifGuide = assert(ns.guides["alliance_gnome_warlock_01_15_p3_ironforge"])
  local dm96055Types, if96055Types = {}, {}
  for _, st in ipairs(dmGuide.steps) do
    for _, tk in ipairs(st.tasks) do
      if tk.questId == 96055 then
        dm96055Types[#dm96055Types + 1] = tk.type
        assert(tk.waypoint and tk.waypoint.mapId == 1426, "Dun Morogh q=96055 task must have mapId=1426")
      end
    end
  end
  for _, st in ipairs(ifGuide.steps) do
    for _, tk in ipairs(st.tasks) do
      if tk.questId == 96055 then
        if96055Types[#if96055Types + 1] = tk.type
        assert(tk.waypoint and tk.waypoint.mapId == 1455, "Ironforge q=96055 task must have mapId=1455")
      end
    end
  end
  assert(#dm96055Types == 1 and dm96055Types[1] == "accept",
    "Dun Morogh must only have accept for q=96055, got count=" .. tostring(#dm96055Types))
  assert(#if96055Types == 2 and if96055Types[1] == "complete" and if96055Types[2] == "turnin",
    "Ironforge must have complete+turnin for q=96055, got count=" .. tostring(#if96055Types))
end

-- 35. AutoAccept must still accept newly-unlocked optional dungeon pickups on a just-completed hub step
do
  local optDungeonGuide = {
    id = "test_optional_dungeon_pickup",
    title = "Optional Dungeon Pickup Test",
    faction = "Alliance",
    steps = {
      {
        id = "s_skipped",
        title = "Skipped Step",
        onlyIf = { classes = { "WARRIOR" } },
        tasks = {
          {
            type = "accept",
            questId = 88001,
            label = "Accept [Wrong Class Optional] (Dungeon)",
            optional = true,
          },
        },
      },
      {
        id = "s_farsen",
        title = "Hub: Earthseer Farsen",
        waypoint = { mapId = 1426, x = 0.6487, y = 0.5847 },
        tasks = {
          {
            type = "turnin",
            questId = 96390,
            label = "Turn in [Nip 'Em in the Bud]",
            npcId = 264936,
            npcName = "Earthseer Farsen",
            onlyIf = { maxLevel = 20 },
          },
          {
            type = "turnin",
            questId = 96391,
            label = "Turn in [Underground Map]",
            npcId = 264936,
            npcName = "Earthseer Farsen",
            onlyIf = { questsActive = { 96391 }, maxLevel = 23 },
          },
          {
            type = "accept",
            questId = 96393,
            label = "Accept [Old Ironforge Incursion] (The Hall of Thanes)",
            npcId = 264936,
            npcName = "Earthseer Farsen",
            optional = true,
            onlyIf = { questsCompleted = { 96391 }, maxLevel = 23 },
          },
          {
            type = "accept",
            questId = 88002,
            label = "Loot [Optional Drop Starter]",
            itemId = 247834,
            optional = true,
          },
        },
      },
      {
        id = "s_travel",
        title = "Travel to Loch Modan",
        tasks = {
          { type = "goto", label = "Travel to Loch Modan", waypoint = { mapId = 1426, x = 0.5, y = 0.5 } },
        },
      },
    },
  }
  ns.guides[optDungeonGuide.id] = optDungeonGuide
  ForeverGuideCharDB.activeGuideId = optDungeonGuide.id
  ForeverGuideCharDB.manualDone = {}
  ForeverGuideCharDB.autoAccept = true
  ForeverGuideCharDB.autoTurnin = true

  state.race = "Gnome"
  state.class = "WARLOCK"
  state.level = 12
  state.completed = { [96390] = true }
  state.active = { [96391] = true }
  ns.ResetAutoAcceptSession()

  C_GossipInfo.GetActiveQuests = function() return gossipActiveQuests end
  C_GossipInfo.GetAvailableQuests = function() return gossipQuests end
  C_GossipInfo.SelectAvailableQuest = function(qid) selectedGossipQuestId = qid end

  -- Before turning in 96391, 96393 is gated by questsCompleted={96391}
  local preById = ns.GetStepAcceptQuests()
  assert(not (preById and preById[96393]), "96393 must not be offered before 96391 is turned in")

  -- Turn in 96391 via HandleQuestComplete -> before QUEST_TURNED_IN fires, pendingTurnin=96391
  -- unlocks 96393 even though assuming 96391 complete advances the active step to s_travel!
  currentNpcGuid = "Creature-0-0-0-0-264936-000001"
  detailQuestId = 96391
  detailQuestTitle = "Underground Map"
  questChoiceCount = 0
  local prevAccepted = acceptedCount
  assert(ns.HandleQuestComplete() == true, "Should auto-complete 96391")
  gossipActiveQuests = {}
  gossipQuests = { { questID = 96393, title = "Old Ironforge Incursion" } }
  selectedGossipQuestId = nil
  now = now + 0.1
  assert(ns.HandleGossipShow() == true and selectedGossipQuestId == 96393,
    "GOSSIP_SHOW during pendingTurnin race must select newly-unlocked optional dungeon quest 96393")

  -- Now QUEST_TURNED_IN(96391) fires and s_farsen is complete (active step is s_travel)
  state.active[96391] = nil
  state.completed[96391] = true
  ns.HandleQuestTurnedIn(96391)
  local visAfter = ns.GetVisibleSteps(optDungeonGuide, 1)
  assert(visAfter[1] and visAfter[1].id == "s_travel", "Active step should have advanced to s_travel")

  local postById, postByTitle = ns.GetStepAcceptQuests()
  assert(postById and postById[96393] == true and postByTitle["Old Ironforge Incursion"] == true,
    "GetStepAcceptQuests must include newly-unlocked optional dungeon quest 96393 from completed s_farsen")
  assert(not postById[88001], "Must not include optional quest from step skipped by step.onlyIf")
  assert(not postById[88002], "Must not include optional item-drop quest from preceding step")

  -- QUEST_DETAIL accepts 96393, then subsequent gossip with only unrelated quest auto-closes
  detailQuestId = 96393
  detailQuestTitle = "Old Ironforge Incursion"
  assert(ns.HandleQuestDetail() == true and acceptedCount == prevAccepted + 1,
    "HandleQuestDetail must accept newly-unlocked optional dungeon quest 96393")
  assert(ns.HandleQuestAccepted(1, 96393) == true)
  state.active[96393] = true
  local afterAcceptById = ns.GetStepAcceptQuests()
  assert(not (afterAcceptById and afterAcceptById[96393]), "Accepted 96393 must no longer be in GetStepAcceptQuests")
  local prevClosed = closedGossipCount
  gossipQuests = { { questID = 99999, title = "Unrelated" } }
  now = now + 0.2
  assert(ns.HandleGossipShow() == true and closedGossipCount == prevClosed + 1,
    "Should auto-close gossip after accepting optional dungeon quest")

  -- Grey guard: at Lvl 25 (> maxLevel 23), 96393 must NOT be auto-accepted
  state.active[96393] = nil
  state.level = 25
  local greyOptById = ns.GetStepAcceptQuests()
  assert(not (greyOptById and greyOptById[96393]), "Grey optional dungeon quest 96393 must not be included at Lvl 25")

  -- Final-step case: when the completed hub was the very last step (no visible steps left)
  state.level = 12
  optDungeonGuide.steps[3] = nil
  assert(#ns.GetVisibleSteps(optDungeonGuide, 1) == 0, "Guide should have no visible steps left")
  local endById = ns.GetStepAcceptQuests()
  assert(endById and endById[96393] == true,
    "GetStepAcceptQuests must still include unlocked optional dungeon quest when guide has no remaining steps")
end

-- 36. Inter-zone goto with destMapId completes only upon entering destMapId (not in source zone or on taxi)
do
  local travelGuide = {
    id = "test_interzone_goto",
    title = "Interzone Goto Test",
    faction = "Alliance",
    steps = {
      {
        id = "s001",
        title = "Travel to Loch Modan",
        waypoint = { mapId = 1426, x = 0.8628, y = 0.513, radius = 40 },
        tasks = {
          {
            type = "goto",
            label = "Travel to Loch Modan",
            destMapId = 1432,
            waypoint = { mapId = 1426, x = 0.8628, y = 0.513, radius = 40 },
          },
        },
      },
    },
  }
  ns.guides[travelGuide.id] = travelGuide
  ForeverGuideCharDB.activeGuideId = travelGuide.id
  ForeverGuideCharDB.manualDone = {}
  local tStep = travelGuide.steps[1]
  local tTask = tStep.tasks[1]

  -- Standing directly on the source-zone border waypoint must NOT complete the step
  state.mapId, state.px, state.py = 1426, 0.8628, 0.513
  state.onTaxi = false
  local doneSrc = ns.EvalTask(travelGuide.id, tStep, 1, tTask)
  assert(doneSrc == false, "Inter-zone goto with destMapId must NOT complete while still in source zone")

  -- Entering destMapId while still on a taxi must NOT complete yet
  state.mapId, state.px, state.py = 1432, 0.34, 0.51
  state.onTaxi = true
  local doneTaxi = ns.EvalTask(travelGuide.id, tStep, 1, tTask)
  assert(doneTaxi == false, "Inter-zone goto with destMapId must NOT complete while on taxi")

  -- Arriving in destMapId off taxi completes the step
  state.onTaxi = false
  local doneDest = ns.EvalTask(travelGuide.id, tStep, 1, tTask)
  assert(doneDest == true, "Inter-zone goto with destMapId must complete upon entering destMapId")

  -- Verify compiled Dun Morogh guide trailing travel step uses South Gate Pass & destMapId=1432
  local dmGuide = assert(ns.guides["alliance_gnome_warlock_01_15_p1_dun_morogh"])
  local dmLast = dmGuide.steps[#dmGuide.steps]
  assert(dmLast.title == "Travel to Loch Modan", "Expected trailing Travel to Loch Modan step")
  assert(dmLast.waypoint and dmLast.waypoint.mapId == 1426 and dmLast.waypoint.x > 0.80,
    "Dun Morogh travel step must target South Gate Pass (x > 0.80), got x=" .. tostring(dmLast.waypoint and dmLast.waypoint.x))
  assert(dmLast.tasks[1] and dmLast.tasks[1].destMapId == 1432,
    "Dun Morogh travel task must set destMapId=1432")
end

print("ALL ADDON ENGINE, AUTO-ACCEPT, DEBUG & COMPILED GUIDE TESTS PASSED (" .. #guideFiles .. " guides verified)")
