-- Arrow.lua: Lightweight draggable directional arrow for WoW: Forever (Interface 16001).
local _, ns = ...

if not CreateFrame then return end

local arrowFrame = CreateFrame("Frame", "ForeverGuideArrow", UIParent)
arrowFrame:SetSize(72, 84)
arrowFrame:SetPoint("TOP", UIParent, "TOP", 0, -110)
arrowFrame:SetMovable(true)
arrowFrame:EnableMouse(true)
arrowFrame:RegisterForDrag("LeftButton")
arrowFrame:SetScript("OnDragStart", arrowFrame.StartMoving)
arrowFrame:SetScript("OnDragStop", arrowFrame.StopMovingOrSizing)
arrowFrame:Hide()

local glowTex = arrowFrame:CreateTexture(nil, "BACKGROUND")
glowTex:SetSize(52, 52)
glowTex:SetPoint("CENTER", arrowFrame, "TOP", 0, -26)
glowTex:SetTexture("Interface\\Minimap\\MinimapArrow")
glowTex:SetBlendMode("ADD")
glowTex:SetVertexColor(0.5, 1.0, 0.6)
glowTex:SetAlpha(0)

local tex = arrowFrame:CreateTexture(nil, "ARTWORK")
tex:SetSize(44, 44)
tex:SetPoint("TOP", arrowFrame, "TOP", 0, -4)
tex:SetTexture("Interface\\Minimap\\MinimapArrow")

local distText = arrowFrame:CreateFontString(nil, "OVERLAY", "GameFontNormalSmall")
distText:SetPoint("TOP", tex, "BOTTOM", 0, -2)
distText:SetTextColor(1, 0.85, 0.2)

local titleText = arrowFrame:CreateFontString(nil, "OVERLAY", "GameFontHighlightSmall")
titleText:SetPoint("TOP", distText, "BOTTOM", 0, -2)
titleText:SetWidth(220)
titleText:SetWordWrap(false)

ns.arrowFrame = arrowFrame
ns.currentTarget = nil

function ns.SetArrowTarget(target)
  ns.currentTarget = target
  if not target then
    arrowFrame:Hide()
    return
  end
  titleText:SetText(target.label or "")
  arrowFrame:Show()
end

local elapsedAcc = 0
arrowFrame:SetScript("OnUpdate", function(_, elapsed)
  elapsedAcc = elapsedAcc + elapsed
  if elapsedAcc < 0.05 then return end
  elapsedAcc = 0

  local target = ns.currentTarget
  if not target then
    arrowFrame:Hide()
    return
  end

  if target.useItem then
    distText:SetText("Use from bags")
    tex:SetVertexColor(0.2, 1.0, 0.3)
    tex:SetRotation(0)
    glowTex:SetRotation(0)
    glowTex:SetAlpha(0.35)
    return
  end

  local pm, px, py = ns.GetPlayerPos()
  if not pm or not px or not py then
    distText:SetText("...")
    return
  end

  local d, dNorth, dWest = ns.GetVectorToTarget(pm, px, py, target.mapId, target.x, target.y)
  if not d then
    local mapInfo = C_Map and C_Map.GetMapInfo and C_Map.GetMapInfo(target.mapId)
    local zoneName = (mapInfo and mapInfo.name) or ("Map " .. tostring(target.mapId))
    distText:SetText("Go to " .. zoneName)
    tex:SetVertexColor(0.5, 0.75, 1.0)
    tex:SetRotation(0)
    glowTex:SetAlpha(0)
    return
  end

  -- dNorth (+North), dWest (+West) -> atan2(dWest, dNorth) is radians CCW from North, matching GetPlayerFacing().
  local worldAngle = math.atan2(dWest, dNorth)
  local facing = (GetPlayerFacing and GetPlayerFacing()) or 0
  local relAngle = (worldAngle - facing + math.pi) % (2 * math.pi) - math.pi
  tex:SetRotation(relAngle)
  glowTex:SetRotation(relAngle)

  local radius = target.radius or 15
  if pm == target.mapId and d <= radius and not target.keepDistance then
    distText:SetText(target.isArea and "In area" or "Arrived")
    tex:SetVertexColor(0.2, 1.0, 0.3)
    glowTex:SetAlpha(0.35)
    return
  end

  if pm ~= target.mapId then
    local mapInfo = C_Map and C_Map.GetMapInfo and C_Map.GetMapInfo(target.mapId)
    local zoneName = (mapInfo and mapInfo.name) or ("Map " .. tostring(target.mapId))
    distText:SetText(string.format("%d yd (%s)", math.floor(d + 0.5), zoneName))
  else
    distText:SetText(string.format("%d yd", math.floor(d + 0.5)))
  end

  -- Subtly light up and shift toward green when facing within ~12.5° of the target.
  local ALIGN_CONE = 0.22
  local absAngle = math.abs(relAngle)
  if absAngle < ALIGN_CONE then
    local align = 1 - (absAngle / ALIGN_CONE)
    tex:SetVertexColor(1.0 - 0.65 * align, 0.85 + 0.15 * align, 0.20 + 0.25 * align)
    glowTex:SetAlpha(0.4 * align)
  else
    tex:SetVertexColor(1.0, 0.85, 0.2)
    glowTex:SetAlpha(0)
  end
end)
