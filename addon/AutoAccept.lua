-- AutoAccept.lua: Auto-accept and auto-turnin quests for the active guide's current step (Interface 16001).
local _, ns = ...

local CLOSE_WINDOW_SECONDS = 2.0

local pendingAcceptQuestId = nil
local pendingAcceptNpcGuid = nil
local pendingTurninQuestId = nil
local pendingTurninNpcGuid = nil
local pendingTurninAt = 0
local sessionActed = false
local sessionNpcGuid = nil
local sessionActedAt = 0

local function getNow()
  return (GetTime and GetTime()) or 0
end

local function getNpcGuid()
  return UnitGUID and UnitGUID("npc") or nil
end

local function clearPending()
  pendingAcceptQuestId = nil
  pendingAcceptNpcGuid = nil
  pendingTurninQuestId = nil
  pendingTurninNpcGuid = nil
  pendingTurninAt = 0
end

local function getActivePendingTurnin()
  if not pendingTurninQuestId then
    return nil, nil
  end
  local npcGuid = getNpcGuid()
  if pendingTurninNpcGuid and npcGuid and npcGuid ~= pendingTurninNpcGuid then
    return nil, nil
  end
  if GetTime and (getNow() - pendingTurninAt) > CLOSE_WINDOW_SECONDS then
    return nil, nil
  end
  return pendingTurninQuestId, pendingTurninNpcGuid
end

local function promotePendingTurnin(questId, npcGuid)
  if questId and questId > 0 and ns.MarkQuestCompleted then
    ns.MarkQuestCompleted(questId)
  end
  sessionActed = true
  sessionNpcGuid = npcGuid or getNpcGuid()
  sessionActedAt = getNow()
end

function ns.ResetAutoAcceptSession()
  clearPending()
  sessionActed = false
  sessionNpcGuid = nil
  sessionActedAt = 0
  if ns.ClearRecentlyCompletedQuests then
    ns.ClearRecentlyCompletedQuests()
  end
end

local function hasActiveAutoSession()
  if not sessionActed then
    return false
  end
  local npcGuid = getNpcGuid()
  if sessionNpcGuid and npcGuid and npcGuid ~= sessionNpcGuid then
    ns.ResetAutoAcceptSession()
    return false
  end
  if GetTime and (getNow() - sessionActedAt) > CLOSE_WINDOW_SECONDS then
    ns.ResetAutoAcceptSession()
    return false
  end
  return true
end

function ns.ShouldAutoAccept()
  local db = ns.InitDB()
  if not db.autoAccept then
    return false
  end
  if IsShiftKeyDown and IsShiftKeyDown() then
    return false
  end
  return true
end

function ns.ShouldAutoTurnin()
  local db = ns.InitDB()
  if not db.autoTurnin then
    return false
  end
  if IsShiftKeyDown and IsShiftKeyDown() then
    return false
  end
  return true
end

local function collectStepTasks(guide, step, taskType, byId, byTitle, optionalOnly)
  if not step or not step.tasks then
    return false
  end
  if not ns.EvalOnlyIf(step.onlyIf) then
    return false
  end
  local found = false
  for ti = 1, #step.tasks do
    local task = step.tasks[ti]
    local okOptional = (not optionalOnly) or (task.optional == true and not task.itemId)
    if task.type == taskType and task.questId and okOptional and ns.EvalOnlyIf(task.onlyIf, task) then
      local done = ns.EvalTask(guide.id, step, ti, task)
      if not done then
        byId[task.questId] = true
        local title = task.label and task.label:match("%[(.-)%]")
        if title and title ~= "" then
          byTitle[title] = true
        end
        found = true
      end
    end
  end
  return found
end

-- Returns lookup tables (byId, byTitle) of incomplete, applicable tasks of the given type
-- ("accept" or "turnin") in the active guide's current visible step (and later steps when
-- includeLaterSteps is true, or optional NPC pickups on preceding completed steps when
-- includePrecedingOptional is true), or nil if none apply.
local function getStepQuests(taskType, includeLaterSteps, includePrecedingOptional)
  local guide = ns.GetActiveGuide and ns.GetActiveGuide()
  if not guide or not ns.GetVisibleSteps then
    return nil, nil
  end
  local visible = ns.GetVisibleSteps(guide, 1)
  local step = visible and visible[1]

  local byId = {}
  local byTitle = {}
  local hasAny = false

  if step then
    hasAny = collectStepTasks(guide, step, taskType, byId, byTitle, false)
  end

  if guide.steps then
    local activeIdx = nil
    if step then
      for si = 1, #guide.steps do
        if guide.steps[si] == step then
          activeIdx = si
          break
        end
      end
    else
      activeIdx = #guide.steps + 1
    end

    if includePrecedingOptional and activeIdx and activeIdx > 1 then
      for si = 1, activeIdx - 1 do
        if collectStepTasks(guide, guide.steps[si], taskType, byId, byTitle, true) then
          hasAny = true
        end
      end
    end

    if includeLaterSteps and activeIdx then
      for si = activeIdx + 1, #guide.steps do
        if collectStepTasks(guide, guide.steps[si], taskType, byId, byTitle, false) then
          hasAny = true
        end
      end
    end
  end

  if not hasAny then
    return nil, nil
  end
  return byId, byTitle
end

function ns.GetStepAcceptQuests()
  return getStepQuests("accept", false, true)
end

local function getStepAcceptQuestsWithAssumed(assumedQuestId)
  if not assumedQuestId then
    return nil, nil
  end
  local prev = ns.assumedCompletedQuestId
  ns.assumedCompletedQuestId = assumedQuestId
  local byId, byTitle = ns.GetStepAcceptQuests()
  ns.assumedCompletedQuestId = prev
  return byId, byTitle
end

function ns.GetStepTurninQuests()
  return getStepQuests("turnin", true, false)
end

-- Returns lookup tables (byId, byTitle) of ready repeatable helper turn-in quests
-- on the active step (excluding ones whose same-step item prerequisite is still incomplete).
local function getStepRepeatableTurninQuests()
  local guide = ns.GetActiveGuide and ns.GetActiveGuide()
  if not guide or not ns.GetVisibleSteps then
    return nil, nil
  end
  local visible = ns.GetVisibleSteps(guide, 1)
  local step = visible and visible[1]
  if not step or not step.tasks then
    return nil, nil
  end
  local blockedItemQuests = {}
  for ti = 1, #step.tasks do
    local task = step.tasks[ti]
    if task.type == "item" and task.questId and ns.EvalOnlyIf(task.onlyIf, task) then
      if not ns.EvalTask(guide.id, step, ti, task) then
        blockedItemQuests[task.questId] = true
      end
    end
  end
  local byId, byTitle = {}, {}
  local hasAny = false
  for ti = 1, #step.tasks do
    local task = step.tasks[ti]
    if task.type == "turnin" and task.repeatable and task.questId
      and not blockedItemQuests[task.questId]
      and ns.EvalOnlyIf(task.onlyIf, task) then
      if not ns.EvalTask(guide.id, step, ti, task) then
        byId[task.questId] = true
        local title = task.label and task.label:match("%[(.-)%]")
        if title and title ~= "" then
          byTitle[title] = true
        end
        hasAny = true
      end
    end
  end
  if not hasAny then
    return nil, nil
  end
  return byId, byTitle
end

local function matchesWanted(questId, title, byId, byTitle)
  if questId and questId > 0 then
    return byId[questId] == true
  end
  if title and title ~= "" then
    return byTitle[title] == true
  end
  return false
end

function ns.HandleQuestAccepted(arg1, arg2)
  -- Classic fires (questLogIndex, questId); Retail fires (questId).
  local acceptedId = (type(arg2) == "number" and arg2) or arg1
  if pendingAcceptQuestId and acceptedId == pendingAcceptQuestId then
    sessionActed = true
    sessionNpcGuid = pendingAcceptNpcGuid
    sessionActedAt = getNow()
    pendingAcceptQuestId = nil
    pendingAcceptNpcGuid = nil
    return true
  end
  return false
end

function ns.HandleQuestTurnedIn(questId)
  if questId and questId > 0 then
    if ns.MarkQuestCompleted then
      ns.MarkQuestCompleted(questId)
    end
    if ns.MarkRepeatableQuestTurnedIn then
      ns.MarkRepeatableQuestTurnedIn(questId)
    end
  end
  if pendingTurninQuestId and questId == pendingTurninQuestId then
    sessionActed = true
    sessionNpcGuid = pendingTurninNpcGuid
    sessionActedAt = getNow()
    pendingTurninQuestId = nil
    pendingTurninNpcGuid = nil
    pendingTurninAt = 0
    return true
  end
  return false
end

function ns.HandleGossipShow()
  local pendingTurnin, pendingNpc = getActivePendingTurnin()
  clearPending()
  local canTurnin = ns.ShouldAutoTurnin()
  local canAccept = ns.ShouldAutoAccept()
  if not canTurnin and not canAccept then return false end
  if not C_GossipInfo then return false end

  if canTurnin and C_GossipInfo.GetActiveQuests and C_GossipInfo.SelectActiveQuest then
    local turninById, turninByTitle = ns.GetStepTurninQuests()
    if turninById then
      local activeQuests = C_GossipInfo.GetActiveQuests()
      if activeQuests then
        for i = 1, #activeQuests do
          local q = activeQuests[i]
          if q and q.isComplete and q.questID and matchesWanted(q.questID, q.title, turninById, turninByTitle) then
            C_GossipInfo.SelectActiveQuest(q.questID)
            return true
          end
        end
      end
    end
  end

  if (canAccept or canTurnin) and C_GossipInfo.GetAvailableQuests and C_GossipInfo.SelectAvailableQuest then
    local quests = C_GossipInfo.GetAvailableQuests()
    if quests and #quests > 0 then
      if canTurnin then
        local repById, repByTitle = getStepRepeatableTurninQuests()
        if repById then
          for i = 1, #quests do
            local q = quests[i]
            if q and q.questID and matchesWanted(q.questID, q.title, repById, repByTitle) then
              C_GossipInfo.SelectAvailableQuest(q.questID)
              return true
            end
          end
        end
      end
      if canAccept then
        local acceptById, acceptByTitle = ns.GetStepAcceptQuests()
        if acceptById then
          for i = 1, #quests do
            local q = quests[i]
            if q and matchesWanted(q.questID, q.title, acceptById, acceptByTitle) and q.questID then
              C_GossipInfo.SelectAvailableQuest(q.questID)
              return true
            end
          end
        end
        if pendingTurnin then
          local nextById, nextByTitle = getStepAcceptQuestsWithAssumed(pendingTurnin)
          if nextById then
            for i = 1, #quests do
              local q = quests[i]
              if q and matchesWanted(q.questID, q.title, nextById, nextByTitle) and q.questID then
                promotePendingTurnin(pendingTurnin, pendingNpc)
                C_GossipInfo.SelectAvailableQuest(q.questID)
                return true
              end
            end
          end
        end
      end
    end
  end

  if hasActiveAutoSession() then
    ns.ResetAutoAcceptSession()
    if C_GossipInfo.CloseGossip then
      C_GossipInfo.CloseGossip()
    elseif CloseGossip then
      CloseGossip()
    end
    return true
  end
  return false
end

function ns.HandleQuestGreeting()
  local pendingTurnin, pendingNpc = getActivePendingTurnin()
  clearPending()
  local canTurnin = ns.ShouldAutoTurnin()
  local canAccept = ns.ShouldAutoAccept()
  if not canTurnin and not canAccept then return false end

  if canTurnin and GetNumActiveQuests and SelectActiveQuest then
    local turninById, turninByTitle = ns.GetStepTurninQuests()
    if turninById then
      local count = GetNumActiveQuests() or 0
      for i = 1, count do
        local questId = GetActiveQuestID and GetActiveQuestID(i) or nil
        local title, isComplete = nil, nil
        if GetActiveTitle then
          title, isComplete = GetActiveTitle(i)
        end
        local ready = false
        if isComplete ~= nil then
          ready = (isComplete == true or isComplete == 1)
        elseif questId and C_QuestLog and C_QuestLog.IsComplete then
          ready = C_QuestLog.IsComplete(questId) == true
        end
        if ready and matchesWanted(questId, title, turninById, turninByTitle) then
          SelectActiveQuest(i)
          return true
        end
      end
    end
  end

  if (canAccept or canTurnin) and GetNumAvailableQuests and SelectAvailableQuest then
    local count = GetNumAvailableQuests() or 0
    if count > 0 then
      if canTurnin then
        local repById, repByTitle = getStepRepeatableTurninQuests()
        if repById then
          for i = 1, count do
            local questId = nil
            if GetAvailableQuestInfo then
              local _, _, _, _, qid = GetAvailableQuestInfo(i)
              questId = qid
            end
            local title = GetAvailableTitle and GetAvailableTitle(i)
            if matchesWanted(questId, title, repById, repByTitle) then
              SelectAvailableQuest(i)
              return true
            end
          end
        end
      end
      if canAccept then
        local acceptById, acceptByTitle = ns.GetStepAcceptQuests()
        if acceptById then
          for i = 1, count do
            local questId = nil
            if GetAvailableQuestInfo then
              local _, _, _, _, qid = GetAvailableQuestInfo(i)
              questId = qid
            end
            local title = GetAvailableTitle and GetAvailableTitle(i)
            if matchesWanted(questId, title, acceptById, acceptByTitle) then
              SelectAvailableQuest(i)
              return true
            end
          end
        end
        if pendingTurnin then
          local nextById, nextByTitle = getStepAcceptQuestsWithAssumed(pendingTurnin)
          if nextById then
            for i = 1, count do
              local questId = nil
              if GetAvailableQuestInfo then
                local _, _, _, _, qid = GetAvailableQuestInfo(i)
                questId = qid
              end
              local title = GetAvailableTitle and GetAvailableTitle(i)
              if matchesWanted(questId, title, nextById, nextByTitle) then
                promotePendingTurnin(pendingTurnin, pendingNpc)
                SelectAvailableQuest(i)
                return true
              end
            end
          end
        end
      end
    end
  end

  if hasActiveAutoSession() then
    ns.ResetAutoAcceptSession()
    if CloseQuest then
      CloseQuest()
    end
    return true
  end
  return false
end

function ns.HandleQuestDetail()
  local pendingTurnin, pendingNpc = getActivePendingTurnin()
  clearPending()
  if not ns.ShouldAutoAccept() then return false end
  if not GetQuestID or not AcceptQuest then
    return false
  end

  local byId, byTitle = ns.GetStepAcceptQuests()
  local questId = GetQuestID()
  local title = GetTitleText and GetTitleText()
  local matched = byId and matchesWanted(questId, title, byId, byTitle)
  if not matched and pendingTurnin then
    local nextById, nextByTitle = getStepAcceptQuestsWithAssumed(pendingTurnin)
    if nextById and matchesWanted(questId, title, nextById, nextByTitle) then
      promotePendingTurnin(pendingTurnin, pendingNpc)
      matched = true
    end
  end
  if matched then
    if QuestGetAutoAccept and QuestGetAutoAccept() then
      sessionActed = true
      sessionNpcGuid = getNpcGuid()
      sessionActedAt = getNow()
      if AcknowledgeAutoAcceptQuest then
        AcknowledgeAutoAcceptQuest()
      elseif CloseQuest then
        CloseQuest()
      end
    else
      pendingAcceptQuestId = questId
      pendingAcceptNpcGuid = getNpcGuid()
      AcceptQuest()
    end
    return true
  end

  if hasActiveAutoSession() then
    ns.ResetAutoAcceptSession()
    if CloseQuest then
      CloseQuest()
    end
    return true
  end
  return false
end

function ns.HandleQuestProgress()
  clearPending()
  if not ns.ShouldAutoTurnin() then return false end
  if not GetQuestID or not CompleteQuest then
    return false
  end

  local byId, byTitle = ns.GetStepTurninQuests()
  local questId = GetQuestID()
  local title = GetTitleText and GetTitleText()
  if byId and matchesWanted(questId, title, byId, byTitle) and IsQuestCompletable and IsQuestCompletable() then
    CompleteQuest()
    return true
  end

  if hasActiveAutoSession() then
    ns.ResetAutoAcceptSession()
    if CloseQuest then
      CloseQuest()
    end
    return true
  end
  return false
end

function ns.HandleQuestComplete()
  clearPending()
  if not ns.ShouldAutoTurnin() then return false end
  if not GetQuestID or not GetQuestReward then
    return false
  end

  local byId, byTitle = ns.GetStepTurninQuests()
  local questId = GetQuestID()
  local title = GetTitleText and GetTitleText()
  if byId and matchesWanted(questId, title, byId, byTitle) then
    local numChoices = (GetNumQuestChoices and GetNumQuestChoices()) or 0
    if numChoices > 1 then
      -- Multiple reward choices: leave open for the player to choose.
      return false
    end
    pendingTurninQuestId = questId
    pendingTurninNpcGuid = getNpcGuid()
    pendingTurninAt = getNow()
    GetQuestReward(numChoices == 1 and 1 or 0)
    return true
  end

  if hasActiveAutoSession() then
    ns.ResetAutoAcceptSession()
    if CloseQuest then
      CloseQuest()
    end
    return true
  end
  return false
end

if CreateFrame then
  local frame = CreateFrame("Frame")
  frame:RegisterEvent("GOSSIP_SHOW")
  frame:RegisterEvent("QUEST_GREETING")
  frame:RegisterEvent("QUEST_DETAIL")
  frame:RegisterEvent("QUEST_ACCEPTED")
  frame:RegisterEvent("QUEST_PROGRESS")
  frame:RegisterEvent("QUEST_COMPLETE")
  frame:RegisterEvent("QUEST_TURNED_IN")
  frame:SetScript("OnEvent", function(_, event, arg1, arg2)
    if event == "GOSSIP_SHOW" then
      ns.HandleGossipShow()
    elseif event == "QUEST_GREETING" then
      ns.HandleQuestGreeting()
    elseif event == "QUEST_DETAIL" then
      ns.HandleQuestDetail()
    elseif event == "QUEST_ACCEPTED" then
      ns.HandleQuestAccepted(arg1, arg2)
    elseif event == "QUEST_PROGRESS" then
      ns.HandleQuestProgress()
    elseif event == "QUEST_COMPLETE" then
      ns.HandleQuestComplete()
    elseif event == "QUEST_TURNED_IN" then
      ns.HandleQuestTurnedIn(arg1)
    end
  end)
end
