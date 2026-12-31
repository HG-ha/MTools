# -*- coding: utf-8 -*-
"""GGUF 模型输入输出模态与多模态参考配额策略动态解析。"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Callable, Optional
from .catalog import _SHARD_RE, _is_ple_or_ngram_gguf
from .inspector import inspect_gguf_file, is_image_to_svg_model, _collect_local_binary_traits


_AUDIO_ONLY_ARCH_MARKERS: tuple[str, ...] = (
    "qwen2-audio", "qwen2_audio", "qwen3-audio", "qwen3_audio",
    "voxtral", "ultravox", "whisper",
)
_NO_CLONE_TTS_MARKERS: tuple[str, ...] = (
    "customvoice", "custom_voice", "custom-voice",
    "voicedesign", "voice_design", "voice-design",
    "no-clone", "no_clone", "noclone",
)
_CLONE_TTS_RE = re.compile(
    r"(?:^|[-_.\s/])("
    r"chatterbox|outetts|voxcpm\d*|cosyvoice\d*|zonos\d*|indextts\d*|index[-_]tts\d*|"
    r"f5[-_]tts|f5tts|spark[-_]?tts|qwen3[-_]?tts|pocket[-_]?tts|"
    r"fish[-_]?speech|voice[-_]?clone|clone"
    r")(?:$|[-_.\s/])"
)
_H3_VIDEO_MARKERS: tuple[str, ...] = (
    "minimax-h3", "minimax_h3", "minimaxh3", "hyperflow-h3", "hyperflow_h3", "mmh3",
)
_S2V_RE = re.compile(r"(?:^|[-_.\s/])s2v(?:$|[-_.\s/])")
_T2V_RE = re.compile(r"(?:^|[-_.\s/])t2v(?:$|[-_.\s/])")
_I2V_OR_TI2V_RE = re.compile(r"(?:^|[-_.\s/])(?:i2v|ti2v)(?:$|[-_.\s/])")


def _classify_video_input_flags(
    rec: dict[str, Any],
    main_meta: dict[str, Any],
    low: str,
    is_local: bool,
    has_clip_vis: bool,
) -> tuple[bool, bool, bool, bool, bool]:
    """统一判定视频生成模型的输入条件模式，确保 io_modalities 与 reference_policy 优先级严格一致。

    返回 (is_ref2va, is_s2v, is_ctrl_vid, is_flf, is_pure_t2v)。
    """
    arch = str(main_meta.get("architecture") or "").lower()
    t_family = str(main_meta.get("tensor_family") or "").lower()
    has_audio_vae = bool(
        rec.get("audio_vae")
        or (
            str(rec.get("audio_vae_path") or "").strip()
            and (not is_local or Path(str(rec.get("audio_vae_path"))).is_file())
        )
    )
    has_audio_enc = bool(
        rec.get("audio_encoder")
        or (
            str(rec.get("audio_encoder_path") or "").strip()
            and (not is_local or Path(str(rec.get("audio_encoder_path"))).is_file())
        )
    )
    has_h3_marker = any(k in low for k in _H3_VIDEO_MARKERS) and not any(
        k in low for k in ("h3-image", "h3_image")
    )
    is_av_dit = t_family == "minimax_h3_av" or (arch == "ltx2" and has_h3_marker)
    explicit_flf_name = any(k in low for k in ("flf2v", "fl2va", "first-last", "first_last"))
    explicit_t2v_only = bool(_T2V_RE.search(low)) and not any(
        k in low for k in ("i2v", "ti2v", "ref2va", "fl2va", "flf2v")
    )
    is_h3_multi_repo = (
        not is_local
        and not explicit_flf_name
        and not explicit_t2v_only
        and has_h3_marker
    )
    is_ref2va = (
        ("ref2va" in low)
        or is_h3_multi_repo
        or (
            is_av_dit
            and has_audio_vae
            and not explicit_flf_name
            and not explicit_t2v_only
            and (has_h3_marker or t_family == "minimax_h3_av")
        )
    )
    is_ctrl_vid = bool(main_meta.get("has_vace_tensors")) or any(
        k in low for k in ("vace", "fun-control", "fun_control", "control-video", "control_video")
    )
    is_s2v = (
        bool(main_meta.get("has_vid_audio_tensors"))
        or has_audio_enc
        or bool(_S2V_RE.search(low))
    )
    is_flf = (
        bool(main_meta.get("has_flf_tensors"))
        or explicit_flf_name
        or (is_av_dit and not is_ref2va and not explicit_t2v_only and not bool(_I2V_OR_TI2V_RE.search(low)))
    )
    patch_in_ch = int(main_meta.get("patch_in_channels") or 0)
    is_pure_t2v = (
        not is_ref2va
        and not is_s2v
        and not is_ctrl_vid
        and not is_flf
        and not has_clip_vis
        and not bool(main_meta.get("has_img_emb_tensors"))
        and (
            explicit_t2v_only
            or (
                bool(main_meta.get("valid_gguf"))
                and patch_in_ch == 16
                and (
                    arch in ("wan", "wan2", "hunyuan_video", "cogvideo", "cogvideox", "mochi")
                    or int(main_meta.get("n_tensors") or 0) >= 20
                )
                and not bool(_I2V_OR_TI2V_RE.search(low))
            )
        )
    )
    return is_ref2va, is_s2v, is_ctrl_vid, is_flf, is_pure_t2v


def resolve_model_io_modalities(item: dict[str, Any]) -> dict[str, Any]:
    """精准解析模型的输入模态与输出模态（如 文字/图片/视频/语音 输入 -> 文字/图片/视频/语音/音乐/SVG 输出）。

    判定优先级：
    1. 本地已安装模型：读取真实 GGUF 二进制头与张量签名 + 本地配套 mmproj / clip_vision / llm_vision 权重文件（零文件名依赖动态适配）；
    2. 已探测文件树的远程模型：根据仓库内是否存在真实 mmproj / i2v / clip_vision 等组件文件校验；
    3. 尚未探测文件树的远程列表项：根据仓库名与标签预标记，下载或探测完成后由二进制头自动精准校准。
    """
    cap = str(item.get("capability") or "chat")
    main_meta, mm_meta, is_local, has_mmproj, has_clip_vis, has_llm_vis = _collect_local_binary_traits(item)
    low = " ".join(
        [
            *(str(item.get(k) or "") for k in ("repo_id", "title", "id", "model_path", "remote_rel_path")),
            str(main_meta.get("name") or ""),
            str(main_meta.get("model_hint") or ""),
            str(mm_meta.get("name") or ""),
        ]
    ).lower()
    verified = bool(item.get("_size_probed") or item.get("io_verified") or is_local)
    arch = str(main_meta.get("architecture") or "").lower()
    t_family = str(main_meta.get("tensor_family") or "").lower()

    if is_local:
        has_vis_mm = bool(mm_meta.get("has_vision_encoder") or main_meta.get("has_vision_encoder"))
        has_in_aud_mm = bool(mm_meta.get("has_input_audio_encoder") or main_meta.get("has_input_audio_encoder"))
        has_gen_aud_mm = bool(
            mm_meta.get("has_gen_audio_encoder")
            or (mm_meta.get("has_audio_encoder") and not has_vis_mm and not has_in_aud_mm)
        )
        # 若本地 GGUF 为真实二进制权重但并无 mmproj 且内部无视觉/输入音频编码器，修正虚标的 vision
        if cap == "vision" and main_meta.get("valid_gguf") and not has_mmproj and not has_vis_mm and not has_in_aud_mm:
            cap = "chat"
        elif cap == "chat" and has_mmproj and (has_vis_mm or has_in_aud_mm) and not has_gen_aud_mm:
            cap = "vision"
    elif item.get("_size_probed") and cap == "vision" and not has_mmproj:
        cap = "chat"

    if cap == "image_gen":
        is_pure_t2i = (
            t_family in ("z_image_l2p", "ming_image")
            or arch in ("z_image_l2p", "ming_image")
            or any(k in low for k in ("z-image-l2p", "z_image_l2p", "zimagel2p", "ming-image", "ming_image", "sensenova"))
            or (
                ("moss-image" in low or "moss_image" in low)
                and not has_llm_vis
            )
        )
        inputs = ["文字"] if is_pure_t2i else ["文字", "图片"]
        outputs = ["图片"]
    elif cap == "video_gen":
        is_ref2va, is_s2v, is_ctrl_vid, _is_flf, is_pure_t2v = _classify_video_input_flags(
            item, main_meta, low, is_local, has_clip_vis
        )
        if is_ref2va:
            inputs = ["文字", "图片", "视频", "语音"]
        elif is_s2v:
            inputs = ["文字", "图片", "语音"]
        elif is_ctrl_vid:
            inputs = ["文字", "图片", "视频"]
        elif is_pure_t2v:
            inputs = ["文字"]
        else:
            inputs = ["文字", "图片"]
        outputs = ["视频"]
    elif cap == "tts":
        mm_valid = bool(mm_meta.get("valid_gguf"))
        main_valid = bool(main_meta.get("valid_gguf"))
        no_clone = any(k in low for k in _NO_CLONE_TTS_MARKERS)
        clone_name_hit = (not no_clone) and bool(_CLONE_TTS_RE.search(low))
        if mm_valid or (main_valid and (main_meta.get("has_speaker_encoder") or main_meta.get("embedded_voices"))):
            supports_clone = bool(mm_meta.get("has_speaker_encoder") or main_meta.get("has_speaker_encoder"))
            if not supports_clone and not (mm_meta.get("embedded_voices") or main_meta.get("embedded_voices")):
                supports_clone = clone_name_hit
        else:
            supports_clone = clone_name_hit
        inputs = ["文字", "语音"] if supports_clone else ["文字"]
        outputs = ["语音"]
    elif cap == "music_gen":
        inputs = ["文字"]
        outputs = ["音乐"]
    elif cap == "svg":
        merged_svg_meta = {
            **main_meta,
            "projector_type": mm_meta.get("projector_type") or main_meta.get("projector_type") or "",
            "tags": [*(main_meta.get("tags") or []), *(mm_meta.get("tags") or [])],
        }
        is_img2svg = is_image_to_svg_model({**item, "capability": cap, "has_mmproj": has_mmproj, "gguf_meta": merged_svg_meta})
        inputs = ["图片"] if is_img2svg else ["文字"]
        outputs = ["SVG"]
    elif cap == "vision":
        mm_valid = bool(mm_meta.get("valid_gguf"))
        is_audio_only_arch = (
            arch in _AUDIO_ONLY_ARCH_MARKERS
            or any(k in low for k in _AUDIO_ONLY_ARCH_MARKERS)
        ) and not any(k in low for k in ("-omni", "_omni", "minicpm-o"))
        has_vis = bool(mm_meta.get("has_vision_encoder") or main_meta.get("has_vision_encoder")) if mm_valid else (not is_audio_only_arch)
        has_aud = bool(mm_meta.get("has_input_audio_encoder") or main_meta.get("has_input_audio_encoder")) or (
            not mm_valid
            and any(k in low for k in ("-omni", "_omni", "minicpm-o", "qwen2.5-omni", "qwen3-omni", *_AUDIO_ONLY_ARCH_MARKERS))
        )
        proj_low = str(mm_meta.get("projector_type") or main_meta.get("projector_type") or "").lower()
        is_ocr_only = proj_low in ("deepseekocr", "got_ocr", "nougat") or any(
            k in low for k in ("got-ocr", "got_ocr", "paddleocr", "deepseek-ocr", "deepseekocr", "nougat", "olmocr", "monkeyocr")
        )
        native_ctx = int(main_meta.get("context_length") or 0)
        inputs = ["文字"]
        if has_vis:
            inputs.append("图片")
            if not is_ocr_only and (native_ctx == 0 or native_ctx >= 4096):
                inputs.append("视频")
        if has_aud:
            inputs.append("语音")
        outputs = ["文字"]
    else:
        inputs = ["文字"]
        outputs = ["文字"]

    return {
        "capability": cap,
        "inputs": inputs,
        "outputs": outputs,
        "input_label": f"{' / '.join(inputs)} 输入",
        "output_label": f"{' / '.join(outputs)} 输出",
        "compact_label": f"{'·'.join(inputs)} → {'·'.join(outputs)}",
        "verified": verified,
    }


def resolve_model_reference_policy(item: Optional[dict[str, Any]], *, ctx_size: int = 0) -> dict[str, Any]:
    """基于 GGUF 二进制头与张量签名动态解析任意模型的多模态参考数量上限、专属槽位角色与素材合规约束。

    对齐底层引擎真实约束（零文件名依赖支持未知/自定义/重命名 GGUF 模型）：
    - llama-server (mtmd)：按 mmproj 视觉分块几何 (image_max_pixels / image_size / patch_size / spatial_merge_size / query_num)
      与 context_length 动态估算单图视觉 Token 密度并分配图片上限、自适应分辨率阶梯、视频关键帧数与 Omni/Audio 音频时长；
    - sd-cli -M img_gen：按张量家族与附属编码器动态区分纯文生图 (z_image_l2p / ming_image)、单底图潜空间重绘 (z_image / SDXL / SD3 / Flux.1 -i --strength)
      与多参考图一致性编辑 (ref_image_* / .image_cond / ref_time_in / llm_vision / Flux.2~3 / Kontext / Qwen-Image -r x1~4)；
    - sd-cli -M vid_gen：按 5D 卷积通道与条件张量动态区分纯文生视频 (T2V, C_in=16 无 img_emb)、单首帧 (I2V/TI2V -i)、
      首尾双帧 (img_emb.emb_pos / ltx2 FL2VA -i + --end-img)、全参考音视频 (Ref2VA -r + --ref-video + --ref-audio)、
      音频驱动数字人 (audio_injector / S2V -i + --audio) 及动作控制视频 (vace_blocks --control-video)；
    - llama-tts：按 mmproj 说话人编码器张量 (a.spk / spkenc / clip.audio.spk.*) 与内嵌音色表动态区分零样本声音克隆与固定音色。
    """
    rec = dict(item or {})
    main_meta, mm_meta, is_local, has_mmproj, _, has_llm_vis = _collect_local_binary_traits(rec)
    io_spec = resolve_model_io_modalities(rec)
    cap = str(io_spec.get("capability") or rec.get("capability") or "chat")
    in_mods = list(io_spec.get("inputs") or ["文字"])
    arch = str(main_meta.get("architecture") or "").lower()
    t_family = str(main_meta.get("tensor_family") or "").lower()
    low = " ".join(
        [
            *(str(rec.get(k) or "") for k in ("repo_id", "title", "id", "model_path", "remote_rel_path")),
            str(main_meta.get("name") or ""),
            str(main_meta.get("model_hint") or ""),
            str(mm_meta.get("name") or ""),
        ]
    ).lower()

    policy: dict[str, Any] = {
        "capability": cap,
        "mode": "text_only",
        "summary": "纯文本输入",
        "min_images": 0,
        "max_images": 0,
        "image_role": "none",          # none | vlm | img2svg | init_img | ref_images | first_frame | first_last_frame
        "supports_end_image": False,
        "supports_strength": False,
        "max_image_side": 1536,
        "est_tokens_per_image": 0,
        "max_videos": 0,
        "video_role": "none",          # none | vlm_frames | ref_videos | control_video
        "max_video_duration_s": 0.0,
        "target_video_fps": 0,
        "vlm_max_video_frames": 0,
        "max_audios": 0,
        "audio_role": "none",          # none | omni_audio | ref_audios | driving_audio | speaker_clone
        "min_audio_duration_s": 0.0,
        "max_audio_duration_s": 0.0,
        "recommended_audio_s": [0.0, 0.0],
        "max_docs": 0,
    }

    if cap == "svg":
        merged_svg_meta = {
            **main_meta,
            "projector_type": mm_meta.get("projector_type") or main_meta.get("projector_type") or "",
            "tags": [*(main_meta.get("tags") or []), *(mm_meta.get("tags") or [])],
        }
        if is_image_to_svg_model({**rec, "capability": cap, "has_mmproj": has_mmproj, "gguf_meta": merged_svg_meta}):
            policy.update({
                "mode": "img2svg",
                "min_images": 1,
                "max_images": 1,
                "image_role": "img2svg",
                "max_image_side": 2048,
                "max_docs": 0,
                "summary": "固定 1 张待矢量化图片（自动 2048×2048 白底合成与灰边规整）",
            })
        else:
            policy.update({
                "mode": "text2svg",
                "max_docs": 4,
                "summary": "文字生成 SVG（最多附加 4 份参考文档，不支持图片输入）",
            })
        return policy

    if cap == "image_gen":
        if "图片" not in in_mods:
            policy.update({
                "mode": "t2i_only",
                "summary": "纯文生图架构（底层不支持参考图或底图重绘）",
            })
            return policy

        is_z_image = (
            t_family == "z_image"
            or arch in ("z_image", "z_image_l2p")
            or any(k in low for k in ("z-image", "z_image", "zimage"))
        )
        is_multi_ref_edit = (not is_z_image) and (
            bool(main_meta.get("has_ref_image_tensors"))
            or t_family in ("flux_edit", "qwen_image")
            or has_llm_vis
            or arch in ("flux2", "flux3", "qwen_image", "qwen_image_layered", "lumina2", "omnigen", "minimax_h3_image", "minimax-h3-image")
            or any(
                k in low
                for k in (
                    "flux-3", "flux3", "flux_3", "flux.3",
                    "flux-2", "flux2", "flux_2", "flux.2",
                    "kontext",
                    "qwen-image", "qwen_image", "qwenimage",
                    "minimax-h3-image", "minimax_h3_image", "p-h3-image", "p_h3_image",
                    "omnigen", "lumina-image-2", "lumina2", "fibo-edit",
                )
            )
            or (("moss-image" in low or "moss_image" in low) and has_llm_vis)
        )
        if is_multi_ref_edit:
            policy.update({
                "mode": "multi_ref_image",
                "max_images": 4,
                "image_role": "ref_images",
                "supports_strength": False,
                "max_image_side": 1536,
                "summary": "支持 1~4 张多参考图（主体/风格/构图联合参考，自动等比规整防爆显存）",
            })
        elif is_z_image:
            policy.update({
                "mode": "z_image_init",
                "max_images": 1,
                "image_role": "init_img",
                "supports_strength": True,
                "max_image_side": 2048,
                "summary": "最多 1 张参考底图重绘（Z-Image 不支持 -r 多参考图，走潜空间重绘并自动对齐分辨率）",
            })
        else:
            policy.update({
                "mode": "single_init_image",
                "max_images": 1,
                "image_role": "init_img",
                "supports_strength": True,
                "max_image_side": 2048,
                "summary": "最多 1 张参考底图（潜空间加噪重绘，可调重绘幅度并自动对齐目标尺寸）",
            })
        return policy

    if cap == "video_gen":
        if "图片" not in in_mods and "视频" not in in_mods and "语音" not in in_mods:
            policy.update({
                "mode": "t2v_only",
                "summary": "纯文生视频模型（不支持参考图片、视频或音频）",
            })
            return policy

        is_ref2va, is_s2v, is_ctrl_vid, is_flf, _is_pure_t2v = _classify_video_input_flags(
            rec, main_meta, low, is_local, bool(rec.get("clip_vision") or rec.get("clip_vision_path"))
        )

        if is_ref2va:
            policy.update({
                "mode": "ref2va",
                "max_images": 4,
                "image_role": "ref_images",
                "max_image_side": 1280,
                "max_videos": 2,
                "video_role": "ref_videos",
                "max_video_duration_s": 10.0,
                "target_video_fps": 24,
                "max_audios": 2,
                "audio_role": "ref_audios",
                "min_audio_duration_s": 0.5,
                "max_audio_duration_s": 30.0,
                "recommended_audio_s": [2.0, 15.0],
                "summary": "支持最多 4 张参考图 + 2 段参考视频（≤10秒/24fps 自动规整）+ 2 段参考音频",
            })
        elif is_s2v:
            policy.update({
                "mode": "speech_to_video",
                "max_images": 1,
                "image_role": "first_frame",
                "supports_end_image": False,
                "max_image_side": 1536,
                "max_audios": 1,
                "audio_role": "driving_audio",
                "min_audio_duration_s": 0.5,
                "max_audio_duration_s": 30.0,
                "recommended_audio_s": [2.0, 15.0],
                "summary": "支持 1 张人物首帧图 + 1 段驱动音频（≤30秒，自动转标准 WAV）",
            })
        elif is_ctrl_vid:
            policy.update({
                "mode": "control_video",
                "max_images": 1,
                "image_role": "first_frame",
                "max_image_side": 1536,
                "max_videos": 1,
                "video_role": "control_video",
                "max_video_duration_s": 12.0,
                "summary": "支持 1 张首帧图 + 1 段动作控制视频（≤12秒，自动抽帧转换为兼容序列）",
            })
        elif is_flf:
            policy.update({
                "mode": "first_last_frame",
                "max_images": 2,
                "image_role": "first_last_frame",
                "supports_end_image": True,
                "max_image_side": 1920,
                "summary": "支持首帧图 + 尾帧图（最多 2 张，自动统一宽高比；该变体不支持参考视频）",
            })
        else:
            policy.update({
                "mode": "first_frame",
                "max_images": 1,
                "image_role": "first_frame",
                "max_image_side": 1920,
                "summary": "最多 1 张首帧参考图（自动按目标视频宽高比居中对齐）",
            })
        return policy

    if cap == "tts":
        if "语音" in in_mods:
            policy.update({
                "mode": "voice_clone",
                "max_audios": 1,
                "audio_role": "speaker_clone",
                "min_audio_duration_s": 0.8,
                "max_audio_duration_s": 25.0,
                "recommended_audio_s": [3.0, 15.0],
                "summary": "最多 1 段参考人声（建议 3~15 秒，超 25 秒自动截取并清洗为单声道 WAV）",
            })
        else:
            policy.update({
                "mode": "fixed_voice",
                "summary": "固定内嵌音色模型（无需且不支持外部参考人声）",
            })
        return policy

    if cap == "music_gen":
        policy.update({
            "mode": "text_to_music",
            "summary": "歌词与曲风标签输入（不支持外部参考音频或图片）",
        })
        return policy

    if cap == "vision":
        native_ctx = int(main_meta.get("context_length") or 0)
        eff_ctx = max(0, int(ctx_size or 0)) or native_ctx or 8192
        has_img = "图片" in in_mods
        has_vid = "视频" in in_mods
        has_aud = "语音" in in_mods

        if not has_img and not has_aud:
            return policy

        if not has_img and has_aud:
            max_auds = 2 if eff_ctx >= 16384 else 1
            policy.update({
                "mode": "audio_chat",
                "max_images": 0,
                "image_role": "none",
                "max_videos": 0,
                "video_role": "none",
                "max_audios": max_auds,
                "audio_role": "omni_audio",
                "min_audio_duration_s": 0.3,
                "max_audio_duration_s": 60.0,
                "recommended_audio_s": [1.0, 30.0],
                "max_docs": 6,
                "summary": f"支持最多 {max_auds} 段语音输入（≤60秒，自动转 16kHz WAV）+ 6 份文档",
            })
            return policy

        # 从真实 mmproj 二进制头动态推算单张图片的视觉 Token 开销，无二进制几何元数据时回退标准阶梯
        v_qnum = int(mm_meta.get("vision_query_num") or 0)
        v_patch = int(mm_meta.get("vision_patch_size") or 0)
        v_merge = max(1, int(mm_meta.get("vision_merge_size") or 1))
        v_max_px = int(mm_meta.get("vision_max_pixels") or 0)
        v_img_sz = int(mm_meta.get("vision_image_size") or 0)
        v_tiles = int(mm_meta.get("vision_max_tiles") or 0)
        proj_low = str(mm_meta.get("projector_type") or main_meta.get("projector_type") or "").lower()

        est_tokens = 0
        if v_qnum > 0:
            est_tokens = max(128, min(2560, v_qnum * max(1, min(v_tiles or 4, 6))))
        elif v_patch > 0 and (v_max_px > 0 or v_img_sz > 0):
            cell = max(8, v_patch * v_merge)
            is_dyn_res = any(k in proj_low for k in ("qwen", "merger", "pixtral", "gemma4", "internvl", "kimivl", "glm4v"))
            if v_max_px > 0:
                eff_px = min(v_max_px, 1280 * 960)
                est_tokens = max(128, int(round(eff_px / float(cell * cell))))
            elif is_dyn_res:
                est_tokens = max(128, int(round((1280 * 960) / float(cell * cell))))
            else:
                per_tile = max(64, int(round((v_img_sz / float(cell)) ** 2)))
                est_tokens = per_tile * (max(1, min(v_tiles, 4)) if v_tiles > 1 else 1)
            est_tokens = max(128, min(2560, est_tokens))

        if est_tokens > 0:
            vis_budget = max(256, int(eff_ctx * 0.60))
            tier_cap = 8 if eff_ctx <= 4096 else (10 if eff_ctx <= 8192 else (12 if eff_ctx <= 32768 else 16))
            max_imgs = max(1, min(tier_cap, vis_budget // est_tokens))
            frame_cost = max(128, int(round(est_tokens * 0.70)))
            max_vframes = max(4, min(16, vis_budget // frame_cost))
            if v_max_px > 0:
                max_side = max(768, min(2048, int(round((v_max_px * 1.33) ** 0.5))))
            else:
                max_side = 1024 if eff_ctx <= 4096 else (1280 if eff_ctx <= 8192 else 1536)
        else:
            est_tokens = 1024
            if eff_ctx <= 4096:
                max_imgs, max_vframes, max_side = 2, 4, 1024
            elif eff_ctx <= 8192:
                max_imgs, max_vframes, max_side = 4, 6, 1280
            elif eff_ctx <= 32768:
                max_imgs, max_vframes, max_side = 8, 8, 1536
            else:
                max_imgs, max_vframes, max_side = 12, 12, 1536

        max_vids = (2 if eff_ctx >= 32768 else 1) if has_vid else 0
        max_auds = (2 if eff_ctx >= 32768 else 1) if has_aud else 0

        parts_desc = [f"最多 {max_imgs} 张图片"]
        if max_vids > 0:
            parts_desc.append(f"{max_vids} 段视频（自适应抽取 {max_vframes} 帧）")
        if max_auds > 0:
            parts_desc.append(f"{max_auds} 段语音（≤60秒）")
        parts_desc.append("6 份文档")

        policy.update({
            "mode": "omni_chat" if has_aud else ("vision_video_chat" if has_vid else "vision_chat"),
            "max_images": max_imgs,
            "image_role": "vlm",
            "max_image_side": max_side,
            "est_tokens_per_image": est_tokens,
            "max_videos": max_vids,
            "video_role": "vlm_frames" if max_vids > 0 else "none",
            "max_video_duration_s": 300.0 if max_vids > 0 else 0.0,
            "vlm_max_video_frames": max_vframes if max_vids > 0 else 0,
            "max_audios": max_auds,
            "audio_role": "omni_audio" if max_auds > 0 else "none",
            "min_audio_duration_s": 0.3 if max_auds > 0 else 0.0,
            "max_audio_duration_s": 60.0 if max_auds > 0 else 0.0,
            "recommended_audio_s": [1.0, 30.0] if max_auds > 0 else [0.0, 0.0],
            "max_docs": 6,
            "summary": "支持 " + " + ".join(parts_desc) + "（多图自动阶梯缩放防爆上下文）",
        })
        return policy

    # 默认 chat 纯文本模型
    policy.update({
        "mode": "text_chat",
        "max_docs": 6,
        "summary": "纯文本对话模型（最多附加 6 份文档阅读，不支持图片/音视频）",
    })
    return policy


def check_missing_gguf_shards(model_path_str: str, model_record: Optional[dict[str, Any]] = None) -> list[str]:
    """检查模型包完整性：涵盖 -00001-of-0000N.gguf 兄弟分卷、--ple 关联词表分片以及误将附属 PLE 分片当主模型的情况。"""
    if not model_path_str:
        return []
    p = Path(str(model_path_str))
    if _is_ple_or_ngram_gguf(p.name):
        return ["主模型权重文件（当前仅下载了附属词表分片）"]
    hdr = inspect_gguf_file(p) if p.is_file() else {}
    if hdr.get("aux_role") == "ple":
        return ["主模型权重文件（当前仅下载了附属词表分片）"]

    missing: list[str] = []
    m = _SHARD_RE.match(p.name)
    if m:
        prefix, _, total_s = m.group(1), m.group(2), m.group(3)
        total_n = int(total_s)
        if 1 < total_n <= 256:
            for idx in range(1, total_n + 1):
                shard_name = f"{prefix}-{idx:05d}-of-{total_n:05d}.gguf"
                sp = p.parent / shard_name
                if not sp.is_file() or sp.stat().st_size <= 0:
                    missing.append(shard_name)

    if isinstance(model_record, dict) and not hdr.get("has_embedded_ple"):
        expected_ple = str(model_record.get("ple_path") or model_record.get("rel_ple_path") or "").strip()
        if expected_ple:
            ple_p = Path(expected_ple)
            if not ple_p.is_file() and p.parent.is_dir():
                cand_sib = p.parent / ple_p.name
                if not cand_sib.is_file() or cand_sib.stat().st_size <= 0:
                    missing.append(ple_p.name)
    return missing
