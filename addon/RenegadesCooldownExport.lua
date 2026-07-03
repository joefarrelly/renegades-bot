local rce = {}
local frame, events = CreateFrame("Frame"), {}

-- Passives, GCD-length "cooldowns", and other noise aren't useful for RenegadesBot's
-- TrackedAbility cooldown import -- anything shorter than this is skipped.
local MIN_COOLDOWN_SECONDS = 10

function events.ADDON_LOADED(_, name)
    if name == "RenegadesCooldownExport" and RenegadesCooldownExportDB == nil then
        RenegadesCooldownExportDB = {}
    end
end

frame:SetScript("OnEvent", function(self, event, ...)
    events[event](self, ...)
end)

for k in pairs(events) do
    frame:RegisterEvent(k)
end

SLASH_RENEGADESCOOLDOWNEXPORT1 = "/rce"
SlashCmdList.RENEGADESCOOLDOWNEXPORT = function()
    rce:Export()
end

-- Walks every spellbook tab (class + talents; professions/racials are skipped since
-- RenegadesBot only cares about class cooldowns and universal potions) and records each
-- known, non-passive spell's base cooldown.
function rce.Export(_)
    local db = {}
    local count = 0

    for tabIndex = 1, C_SpellBook.GetNumSpellBookSkillLines() do
        local skillLine = C_SpellBook.GetSpellBookSkillLineInfo(tabIndex)
        if skillLine and not skillLine.isGuild and not skillLine.isProfession then
            for offset = 1, skillLine.numSpellBookItems do
                local index = skillLine.itemIndexOffset + offset
                local itemInfo = C_SpellBook.GetSpellBookItemInfo(index, Enum.SpellBookSpellBank.Player)
                if itemInfo and not itemInfo.isPassive and itemInfo.spellID then
                    local cooldownInfo = C_Spell.GetSpellCooldown(itemInfo.spellID)
                    if cooldownInfo and cooldownInfo.duration and cooldownInfo.isEnabled then
                        local seconds = math.floor(cooldownInfo.duration + 0.5)
                        if seconds >= MIN_COOLDOWN_SECONDS then
                            local spellInfo = C_Spell.GetSpellInfo(itemInfo.spellID)
                            if spellInfo and spellInfo.name then
                                db[spellInfo.name] = seconds
                                count = count + 1
                            end
                        end
                    end
                end
            end
        end
    end

    RenegadesCooldownExportDB = db
    print(("RenegadesCooldownExport: recorded %d ability cooldowns. /reload or log out to save, then upload WTF/Account/<account>/SavedVariables/RenegadesCooldownExport.lua in /setup/."):format(count))
end
