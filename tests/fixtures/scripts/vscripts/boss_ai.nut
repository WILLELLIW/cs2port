// Sample ZE VScript with high-risk Source 1 APIs
BOSS_HP <- 1000;

function StartBossFight()
{
    local boss = Entities.FindByName(null, "boss_physbox");
    if (boss != null)
    {
        SendToConsoleServer("say >>> BOSS FIGHT STARTED <<<");
        NetProps.SetPropInt(boss, "m_iHealth", BOSS_HP);
        AddThinkToEnt(boss, "BossThink");
    }
}

function BossThink()
{
    EntFire("boss_thruster", "Activate", "", 0.0, null);
    return 0.5;
}
