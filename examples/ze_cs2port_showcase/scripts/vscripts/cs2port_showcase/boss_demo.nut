// Original CC0 cs2port showcase Squirrel VScript
BossHP <- 250;
StageActive <- true;

function StartShowcaseBoss()
{
    ScriptPrintMessageChatAll("Showcase Boss Activated! Shoot the glowing core!");
    EntFire("gate_bunker", "Open", "", 2.0);
    AddThinkToEnt(self, "BossThink");
}

function OnCoreDamaged()
{
    BossHP <- 100;
    ScriptPrintMessageChatAll("Showcase Boss weakened!");
}

function BossThink()
{
    EntFire("hud_hold", "Display", "", 0.0);
    return 5.0;
}
