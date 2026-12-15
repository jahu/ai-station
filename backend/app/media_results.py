"""Final media executor identity from a saved reviewed output definition."""


def final_media_executor(media):
    if (
        media.get("kind") == "image"
        and (media.get("request") or {}).get("verify_changes")
        and not (media.get("request") or {}).get("upscale_result")
    ):
        return "image_edit"
    if media.get("kind") == "speech" and (media.get("request") or {}).get("engine") == "fish_s2_pro":
        return "fish_speech"
    if media.get("kind") == "avatar" and (media.get("request") or {}).get("generation_profile") in {
        "sonic_whole_768_v1",
        "sonic_fast_768_v1",
        "wan_s2v_quality_v1",
        "wan_s2v_q4_k_v1",
        "flashhead_lite_v1",
    }:
        return "sonic_whole"
    return {
        "effects": "effects_preview",
        "image": "photo_pipe",
        "music": "ace_step_music",
        "speech": "chatterbox",
        "video": "media_compose",
        "avatar": "media_compose",
    }.get(media.get("kind"))
