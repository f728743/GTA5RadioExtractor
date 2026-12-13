"""Station programme selections backed by the local DAT151 list references."""

SET_LISTS = {
    "radio_13_jazz": {"Original": ["radio_13_jazz_music_edited"], "Island Update": ["wwfm_island_update_music_music"]},
    "radio_14_dance_02": {"Original": ["radio_14_dance_02_music"], "Island Update": ["flylo_island_update_music_music"]},
    "radio_22_dlc_battle_mix1_radio": {f"Mix {i}": [f"battle_mix{i}_radio"] for i in range(1, 5)},
    "radio_35_dlc_hei4_mlr": {
        "Keinemusik · Beach": ["hei4_km_beach_radio_music"],
        "Palms Trax": ["hei4_pt_radio_music"],
        "Keinemusik · Club": ["hei4_km_club_radio_music"],
        "Moodymann": ["hei4_mm_radio_music"],
    },
    "radio_36_audioplayer": {
        "DaM-FunK": ["radio_ap_dlc_23_2"], "Dr. Dre": ["radio_ap_dre"],
        "Lowriders": ["fixer_ap_lowriders_mix"], "NEZ": ["fixer_ap_dscvrbl_mix_1"],
        "ScHoolboy Q": ["fixer_ap_dscvrbl_mix_2"], "Tuner Mix 1": ["tuner_ap_mix1"],
        "Tuner Mix 2": ["tuner_ap_mix2"], "Tuner Mix 3": ["tuner_ap_mix3_part" + part for part in "abcd"],
    },
}


def selections(station, groups, primary):
    """Return labels and lists for the default and any additional programmes."""
    music = [name for name, (role, _) in groups.items() if role == primary]
    services = [name for name in groups if name not in music]
    ordered = station in SET_LISTS or station in {
        "radio_20_thelab", "radio_21_dlc_xm17", "radio_27_dlc_prhei4",
        "radio_23_dlc_xm19_radio", "radio_37_motomami",
    } or primary == "talk"

    if station in SET_LISTS:
        return ordered, [("Все сеты", music + services), *SET_LISTS[station].items()]

    if station == "radio_23_dlc_xm19_radio":
        return ordered, [(label, [n for n in groups if ("takeover" in n) == takeover])
                         for label, takeover in [("Основной эфир", False), ("UK Takeover", True)]]

    if station in ("radio_09_hiphop_old", "radio_03_hiphop_new"):
        core = station + "_core_music"
        prefix = station + "_dd_music_"
        core_services = [n for n in services if n.startswith(station + "_")
                         and "_dd_" not in n and "_dlc_23_2_" not in n]
        shared = [n for n in services if groups[n][0] in ("advert", "news")]
        base = core_services + shared
        variants = []
        for phase in ("launch", "post_launch", "post_launch_update"):
            if prefix + phase not in groups:
                continue
            dj_phase = phase.removesuffix("_update")
            presentation = [n for n in services if n.endswith("_dd_djsolo_" + dj_phase)
                            or n.endswith("_dd_idents_launch") and dj_phase == "launch"]
            tag = "_dd_general" if phase == "launch" else "_pl_general"
            presentation.extend(n for n in services if n.endswith(tag))
            if phase != "launch":
                presentation.extend(n for n in services if "_dlc_23_2_" in n)
            idents = [] if any(groups[n][0] == "ident" for n in presentation) else [
                n for n in core_services if groups[n][0] == "ident"]
            variants.append((phase, [prefix + phase] + shared + idents + presentation))
        if core in groups and variants:
            _, current = variants[-1]
            return ordered, [("Основной и обновлённый эфир", [core] + base + current),
                             ("Основной эфир", [core] + base),
                             *[(p.replace("_", " ").title(), g) for p, g in variants]]

    if station == "radio_34_dlc_hei4_kult":
        return ordered, [("Основной эфир", ["hei4_radio_kult_music"] + services),
                         ("Edit", ["hei4_radio_kult_music_edit"] + services)]

    if station == "radio_02_pop" and "hash_6c8f396c" in groups:
        base = station + "_music"
        return ordered, [("Расширенный эфир", [base, station + "_music_new"] + services),
                         ("Альтернативная редакция", [base, "hash_6c8f396c"] + services),
                         ("Исходный список", [base] + services)]

    return ordered, [("Эфир", list(groups))]
