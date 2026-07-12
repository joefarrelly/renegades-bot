local RE = {}
local frame, events = CreateFrame("Frame"), {}

-- Passives, GCD-length "cooldowns", and other noise aren't useful for RenegadesBot's
-- TrackedAbility cooldown import -- anything shorter than this is skipped.
local MIN_COOLDOWN_SECONDS = 10

function events.ADDON_LOADED(_, name)
    if name == "RenegadesExport" and RenegadesExportDB == nil then
        RenegadesExportDB = {}
    end
end

frame:SetScript("OnEvent", function(self, event, ...)
    events[event](self, ...)
end)

for k in pairs(events) do
    frame:RegisterEvent(k)
end

SLASH_RENEGADESEXPORT1 = "/re"
SlashCmdList.RENEGADESEXPORT = function()
    RE:ExportCooldowns()
end

-- Walks every spellbook tab (class + talents; professions/racials are skipped since
-- RenegadesBot only cares about class cooldowns and universal potions) and records each
-- known, non-passive spell's base cooldown.
--
-- Uses the legacy global GetSpellBaseCooldown, not C_Spell.GetSpellCooldown -- the latter only
-- reports a non-zero duration while a cooldown is actively counting down (0 the rest of the
-- time), so it would silently skip every ability that wasn't on cooldown at the exact moment
-- /re was run. GetSpellBaseCooldown returns the spell's real cooldown length regardless of
-- its current state.
function RE.ExportCooldowns(_)
    local db = {}
    local count = 0

    -- Keyed by spellID, not ability name -- two abilities across different specs of the same
    -- class can share a display name (e.g. Feral's and Guardian's both-named "Berserk" are
    -- different spells with different spellIDs), and keying by name alone would silently
    -- discard whichever one wasn't uploaded most recently. class/spec are recorded per entry
    -- for context on which build produced it.
    local className = UnitClass("player") or ""
    local specName = ""
    local specIndex = GetSpecialization()
    if specIndex then
        local _, name = GetSpecializationInfo(specIndex)
        specName = name or ""
    end

    for tabIndex = 1, C_SpellBook.GetNumSpellBookSkillLines() do
        local skillLine = C_SpellBook.GetSpellBookSkillLineInfo(tabIndex)
        if skillLine and not skillLine.isGuild and not skillLine.isProfession then
            for offset = 1, skillLine.numSpellBookItems do
                local index = skillLine.itemIndexOffset + offset
                local itemInfo = C_SpellBook.GetSpellBookItemInfo(index, Enum.SpellBookSpellBank.Player)
                if itemInfo and not itemInfo.isPassive and itemInfo.spellID then
                    local baseCooldownMs = GetSpellBaseCooldown(itemInfo.spellID)
                    if baseCooldownMs and baseCooldownMs > 0 then
                        local seconds = math.floor(baseCooldownMs / 1000 + 0.5)
                        if seconds >= MIN_COOLDOWN_SECONDS then
                            local spellInfo = C_Spell.GetSpellInfo(itemInfo.spellID)
                            if spellInfo and spellInfo.name then
                                db[itemInfo.spellID] = {
                                    name = spellInfo.name,
                                    cooldown = seconds,
                                    class = className,
                                    spec = specName,
                                }
                                count = count + 1
                            end
                        end
                    end
                end
            end
        end
    end

    -- Merges into whatever's already saved, rather than replacing it, so cooldowns from
    -- different characters/specs (this SavedVariables file is account-wide, not per-character)
    -- can be accumulated across several /re runs and uploaded together in one file -- no class
    -- or spec's spellbook is visible except the one currently active.
    RenegadesExportDB = RenegadesExportDB or {}
    for spellID, info in pairs(db) do
        RenegadesExportDB[spellID] = info
    end

    local total = 0
    for _ in pairs(RenegadesExportDB) do
        total = total + 1
    end

    print(("RenegadesExport: recorded %d ability cooldowns this run (%d total saved). /reload or log out to save, then upload WTF/Account/<account>/SavedVariables/RenegadesExport.lua in /settings/."):format(count, total))
end
