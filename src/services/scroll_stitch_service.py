# -*- coding: utf-8 -*-
"""滚动长截图无缝拼接服务（纯 Python，基于 Pillow + NumPy + OpenCV）。

核心能力：
- 自动过滤相邻完全重复帧（`frames_are_different`）
- 自动识别并裁除固定顶部导航栏 / 底部工具栏（`detect_static_bands`）
- 模板相关性 + 多偏移 SAD 验证计算重叠像素高度（`find_vertical_overlap`）
- 羽化融合拼接支持纵向与横向，内置输出尺寸内存安全上限（`stitch_images`）
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import cv2
import numpy as np
from PIL import Image


ImageInput = Union[str, Path, Image.Image, np.ndarray]


def _to_rgb_array(img: ImageInput) -> np.ndarray:
    """将路径、PIL Image 或 ndarray 统一转换为 RGB uint8 NumPy 数组 (H, W, 3)。"""
    if isinstance(img, np.ndarray):
        arr = img
        if arr.ndim == 2:
            return np.stack([arr, arr, arr], axis=-1).astype(np.uint8)
        if arr.shape[2] == 4:
            return arr[:, :, :3].astype(np.uint8)
        return arr[:, :, :3].astype(np.uint8)
    if isinstance(img, Image.Image):
        return np.array(img.convert("RGB"), dtype=np.uint8)
    p = Path(img)
    if not p.is_file():
        raise FileNotFoundError(f"图片不存在: {p}")
    with Image.open(p) as pil_im:
        return np.array(pil_im.convert("RGB"), dtype=np.uint8)


class ScrollStitchService:
    """长截图自动去重、固定头尾裁切与无缝羽化拼接服务。"""

    def frames_are_different(
        self,
        img_a: ImageInput,
        img_b: ImageInput,
        threshold: float = 0.015,
    ) -> bool:
        """判断两帧画面是否具有足够差异（用于自动去重滚动重复帧）。"""
        a = _to_rgb_array(img_a)
        b = _to_rgb_array(img_b)
        if a.shape[:2] != b.shape[:2]:
            return True
        if a.size == 0 or b.size == 0:
            return False

        # 下采样至固定宽度加速比较并抑制微小压缩噪声
        h, w = a.shape[:2]
        target_w = min(w, 320)
        scale = target_w / float(max(1, w))
        target_h = max(1, int(round(h * scale)))
        sa = cv2.resize(a, (target_w, target_h), interpolation=cv2.INTER_AREA).astype(np.float32)
        sb = cv2.resize(b, (target_w, target_h), interpolation=cv2.INTER_AREA).astype(np.float32)
        mean_abs_diff = float(np.mean(np.abs(sa - sb))) / 255.0
        return mean_abs_diff >= float(threshold)

    def detect_static_bands(
        self,
        frames: Sequence[ImageInput],
        edge_ratio: float = 0.22,
    ) -> Tuple[int, int]:
        """通过相邻帧逐行中位方差检测固定顶部栏（sticky header）与底部栏（sticky footer）像素高度。"""
        if len(frames) < 2:
            return 0, 0

        arrays = [_to_rgb_array(f) for f in frames]
        min_h = min(a.shape[0] for a in arrays)
        min_w = min(a.shape[1] for a in arrays)
        if min_h < 20 or min_w < 10:
            return 0, 0

        # 对齐到统一宽高以便逐行比较
        norm_gray: List[np.ndarray] = []
        sample_w = min(min_w, 360)
        for arr in arrays:
            crop = arr[:min_h, :min_w]
            if crop.shape[1] != sample_w:
                crop = cv2.resize(crop, (sample_w, min_h), interpolation=cv2.INTER_AREA)
            norm_gray.append(cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY).astype(np.float32))

        row_diffs: List[np.ndarray] = []
        for i in range(len(norm_gray) - 1):
            diff = np.abs(norm_gray[i + 1] - norm_gray[i])
            # 单行中位绝对差（抗少量闪烁像素/光标）
            row_diffs.append(np.median(diff, axis=1))
        stacked = np.stack(row_diffs, axis=0)  # (N-1, H)
        row_change = np.median(stacked, axis=0)
        # 检查全帧是否有实际滚动发生；若整图都静止则不误裁为头尾
        if float(np.percentile(row_change, 70)) < 1.5:
            return 0, 0

        static_mask = row_change <= 1.25
        max_band = max(0, int(round(min_h * max(0.0, min(0.45, float(edge_ratio))))))

        top_px = 0
        for y in range(max_band):
            if static_mask[y]:
                top_px += 1
            else:
                break

        bottom_px = 0
        for y in range(min_h - 1, max(min_h - 1 - max_band, -1), -1):
            if static_mask[y]:
                bottom_px += 1
            else:
                break

        # 避免把纯白/纯黑留白误判定为超大 sticky band，保留微小阈值检查
        if top_px > 0:
            # 顶部静态区域至少应有 4 像素
            if top_px < 4:
                top_px = 0
            # 如果整段几乎是单色背景，也保留适度检测逻辑（仍检查是否在内部有滚动）
        if bottom_px > 0 and bottom_px < 4:
            bottom_px = 0

        # 确保裁剪后仍留出足够主体区域
        if min_h - top_px - bottom_px < max(32, int(min_h * 0.35)):
            return 0, 0
        return int(top_px), int(bottom_px)

    def find_vertical_overlap(
        self,
        top_img: ImageInput,
        bottom_img: ImageInput,
        static_top: int = 0,
        static_bottom: int = 0,
    ) -> Tuple[int, float]:
        """计算上下两帧的垂直重叠像素高度与置信度 (overlap_px, confidence)。

        采用粗到细模板相关性（`TM_CCOEFF_NORMED`）+ 多偏移 SAD 验证，返回裁剪 static_top/static_bottom
        后的内容区域重叠高度。
        """
        a_full = _to_rgb_array(top_img)
        b_full = _to_rgb_array(bottom_img)

        ha, wa = a_full.shape[:2]
        hb, wb = b_full.shape[:2]
        st = max(0, min(int(static_top), min(ha, hb) // 3))
        sb = max(0, min(int(static_bottom), min(ha, hb) // 3))

        a_end = max(st + 16, ha - sb)
        b_end = max(st + 16, hb - sb)
        a = a_full[st:a_end, :]
        b = b_full[st:b_end, :]

        if a.shape[0] < 24 or b.shape[0] < 24:
            return 0, 0.0

        # 对齐宽度用于匹配
        target_w = min(a.shape[1], b.shape[1])
        if a.shape[1] != target_w:
            a = cv2.resize(a, (target_w, a.shape[0]), interpolation=cv2.INTER_AREA)
        if b.shape[1] != target_w:
            b = cv2.resize(b, (target_w, b.shape[0]), interpolation=cv2.INTER_AREA)

        # 下采样宽度至 <= 480 做高速模板相关搜索
        scale = min(1.0, 480.0 / float(max(1, target_w)))
        sw = max(32, int(round(target_w * scale)))
        sha = max(16, int(round(a.shape[0] * scale)))
        shb = max(16, int(round(b.shape[0] * scale)))
        ga = cv2.cvtColor(cv2.resize(a, (sw, sha), interpolation=cv2.INTER_AREA), cv2.COLOR_RGB2GRAY)
        gb = cv2.cvtColor(cv2.resize(b, (sw, shb), interpolation=cv2.COLOR_RGB2GRAY), cv2.COLOR_RGB2GRAY)

        # 从 bottom 图像顶部选取若干条纹模板（避开极边缘抗锯齿）
        candidates: List[Tuple[int, float]] = []
        strip_h = max(18, min(64, shb // 4))
        max_start = max(1, min(shb - strip_h, shb // 2))
        offsets = sorted({0, min(strip_h // 2, max_start), min(strip_h, max_start)})

        # 若顶部条带纹理极弱（纯色背景），自动向后寻找方差最大的条带
        for off in offsets:
            tpl = gb[off : off + strip_h, :]
            if float(np.std(tpl)) < 2.0:
                continue
            if sha <= tpl.shape[0] + 1:
                continue
            res = cv2.matchTemplate(ga, tpl, cv2.TM_CCOEFF_NORMED)
            # 按分数取前若干候选峰值
            flat_idx = np.argsort(res[:, 0])[::-1][:5]
            for idx in flat_idx:
                score = float(res[idx, 0])
                if score < 0.35:
                    continue
                # 模板顶部在 ga 中的位置为 idx，对应的重叠区域顶部在 ga 中的位置 = idx - off
                ov_small = sha - (int(idx) - off)
                if 4 <= ov_small <= min(sha, shb):
                    ov_full = int(round(ov_small / scale))
                    candidates.append((ov_full, score))

        # 若所有模板都偏纯色，补充一次纹理最强条带扫描
        if not candidates:
            best_var = -1.0
            best_off = 0
            step = max(8, strip_h // 2)
            for off in range(0, max(1, shb - strip_h), step):
                v = float(np.var(gb[off : off + strip_h, :]))
                if v > best_var:
                    best_var = v
                    best_off = off
            if best_var >= 1.5 and sha > strip_h + 1:
                tpl = gb[best_off : best_off + strip_h, :]
                res = cv2.matchTemplate(ga, tpl, cv2.TM_CCOEFF_NORMED)
                _, max_val, _, max_loc = cv2.minMaxLoc(res)
                if max_val >= 0.35:
                    ov_small = sha - (max_loc[1] - best_off)
                    if 4 <= ov_small <= min(sha, shb):
                        candidates.append((int(round(ov_small / scale)), float(max_val)))

        if not candidates:
            return 0, 0.0

        # 多偏移 SAD 精细验证（在完整分辨率内容图上局部搜索 ±ceil(1/scale)+2 像素）
        best_ov = 0
        best_conf = 0.0
        seen_coarse: set[int] = set()
        ga_full = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY).astype(np.float32)
        gb_full = cv2.cvtColor(b, cv2.COLOR_RGB2GRAY).astype(np.float32)
        ha_c = ga_full.shape[0]
        hb_c = gb_full.shape[0]
        refine_pad = max(3, int(round(2.0 / scale)))

        for ov_est, corr_score in sorted(candidates, key=lambda x: x[1], reverse=True)[:10]:
            bucket = ov_est // max(4, refine_pad)
            if bucket in seen_coarse:
                continue
            seen_coarse.add(bucket)

            lo = max(4, ov_est - refine_pad)
            hi = min(ha_c - 1, hb_c - 1, ov_est + refine_pad)
            local_best_sad = float("inf")
            local_best_ov = ov_est
            for ov in range(lo, hi + 1):
                seg_a = ga_full[ha_c - ov : ha_c, :]
                seg_b = gb_full[0:ov, :]
                # 均匀抽样最多 3 条验证带覆盖重叠区前、中、后，避免单一文字行偶然撞车
                if ov > 120:
                    band_h = 32
                    mids = [0, (ov - band_h) // 2, ov - band_h]
                    sad_parts = [
                        float(np.mean(np.abs(seg_a[m : m + band_h] - seg_b[m : m + band_h])))
                        for m in mids
                    ]
                    sad = float(np.mean(sad_parts))
                else:
                    sad = float(np.mean(np.abs(seg_a - seg_b)))
                if sad < local_best_sad:
                    local_best_sad = sad
                    local_best_ov = ov

            sad_conf = max(0.0, 1.0 - local_best_sad / 48.0)
            # 综合相关系数与 SAD 置信度
            conf = 0.52 * max(0.0, min(1.0, corr_score)) + 0.48 * sad_conf
            if conf > best_conf:
                best_conf = conf
                best_ov = local_best_ov

        if best_conf < 0.42:
            return 0, round(best_conf, 4)
        return int(best_ov), round(min(1.0, best_conf), 4)

    @staticmethod
    def _blend_vertical(canvas: np.ndarray, nxt: np.ndarray, overlap_px: int, feather_px: int) -> np.ndarray:
        """将 nxt 垂直拼接至 canvas 底部，在 overlap_px 区间内按 feather_px 进行线性羽化过渡。"""
        target_w = max(canvas.shape[1], nxt.shape[1])
        if canvas.shape[1] != target_w:
            ch = max(1, int(round(canvas.shape[0] * target_w / canvas.shape[1])))
            canvas = cv2.resize(canvas, (target_w, ch), interpolation=cv2.INTER_AREA)
        if nxt.shape[1] != target_w:
            nh = max(1, int(round(nxt.shape[0] * target_w / nxt.shape[1])))
            nxt = cv2.resize(nxt, (target_w, nh), interpolation=cv2.INTER_AREA)

        ov = max(0, min(int(overlap_px), canvas.shape[0], nxt.shape[0]))
        if ov <= 0:
            return np.concatenate([canvas, nxt], axis=0)

        head = canvas[: canvas.shape[0] - ov, :]
        tail = nxt[ov:, :]
        ov_top = canvas[canvas.shape[0] - ov :, :].astype(np.float32)
        ov_bot = nxt[:ov, :].astype(np.float32)

        f = max(0, min(int(feather_px), ov))
        if f <= 1:
            mid = ov_bot.astype(np.uint8)
        else:
            # 在重叠区中心段做 f 像素羽化渐变，其余直接取较清晰的一侧
            alpha = np.zeros((ov, 1, 1), dtype=np.float32)
            start = (ov - f) // 2
            end = start + f
            alpha[start:end, 0, 0] = np.linspace(0.0, 1.0, end - start, dtype=np.float32)
            alpha[end:, 0, 0] = 1.0
            mid = np.clip(ov_top * (1.0 - alpha) + ov_bot * alpha, 0, 255).astype(np.uint8)

        return np.concatenate([head, mid, tail], axis=0)

    def stitch_images(
        self,
        image_paths: Sequence[ImageInput],
        *,
        direction: str = "vertical",
        crop_sticky: bool = True,
        feather_px: int = 24,
        output_path: Optional[Path | str] = None,
        max_output_dim: int = 24000,
    ) -> Dict[str, Any]:
        """将一组滚动截图无缝拼接为长图。

        Args:
            image_paths: 图片路径或 PIL/ndarray 列表
            direction: `"vertical"` 或 `"horizontal"`
            crop_sticky: 是否自动裁除中间帧的固定顶部/底部（或左/右）栏
            feather_px: 接缝羽化过渡宽度（像素）
            output_path: 输出路径；为空时写入临时 PNG 文件
            max_output_dim: 最大输出边长，防止超长图造成内存溢出

        Returns:
            包含 output_path, width, height, frame_count, sticky_top_px, sticky_bottom_px, seams 的字典
        """
        if not image_paths:
            raise ValueError("请至少提供 1 张截图用于拼接")
        norm_dir = str(direction or "vertical").strip().lower()
        if norm_dir not in ("vertical", "horizontal"):
            raise ValueError(f"不支持的拼接方向: {direction}（仅支持 vertical / horizontal）")

        max_dim = max(512, int(max_output_dim))
        raw_frames = [_to_rgb_array(p) for p in image_paths]

        # 横向拼接通过转置统一复用纵向算法，完成后再转置回来
        transposed = norm_dir == "horizontal"
        frames = [np.ascontiguousarray(np.transpose(f, (1, 0, 2))) for f in raw_frames] if transposed else raw_frames

        # 自动去除相邻重复帧
        deduped: List[np.ndarray] = [frames[0]]
        for nxt in frames[1:]:
            if self.frames_are_different(deduped[-1], nxt):
                deduped.append(nxt)

        # 检测固定头尾栏
        sticky_top = 0
        sticky_bottom = 0
        if crop_sticky and len(deduped) >= 2:
            sticky_top, sticky_bottom = self.detect_static_bands(deduped)

        # 预处理每帧：首帧保留顶部栏、末帧保留底部栏，中间帧裁去固定栏
        canvas = deduped[0].copy()
        if len(deduped) > 1 and sticky_bottom > 0 and canvas.shape[0] > sticky_bottom + 16:
            canvas = canvas[: canvas.shape[0] - sticky_bottom, :]

        # 先对齐首帧尺寸上限
        if canvas.shape[0] > max_dim or canvas.shape[1] > max_dim:
            sc = max_dim / float(max(canvas.shape[0], canvas.shape[1]))
            canvas = cv2.resize(
                canvas,
                (max(1, int(round(canvas.shape[1] * sc))), max(1, int(round(canvas.shape[0] * sc)))),
                interpolation=cv2.INTER_AREA,
            )

        seams: List[Dict[str, Any]] = []
        used_frames = 1
        truncated = False

        for i in range(1, len(deduped)):
            prev_raw = deduped[i - 1]
            cur_raw = deduped[i]
            ov_px, conf = self.find_vertical_overlap(
                prev_raw, cur_raw, static_top=sticky_top, static_bottom=sticky_bottom
            )

            # 裁剪当前帧的固定头部；若非末帧同时裁去固定尾部
            cur_crop_top = sticky_top if sticky_top > 0 and cur_raw.shape[0] > sticky_top + 16 else 0
            cur_crop_bot = (
                sticky_bottom
                if (i < len(deduped) - 1 and sticky_bottom > 0 and cur_raw.shape[0] - cur_crop_top > sticky_bottom + 16)
                else 0
            )
            cur_slice = cur_raw[cur_crop_top : cur_raw.shape[0] - cur_crop_bot if cur_crop_bot else cur_raw.shape[0], :]

            # 当重叠高度 >= cur_slice 可用主体高度时，跳过完全被覆盖的冗余帧
            content_h_cur = cur_raw.shape[0] - sticky_top - sticky_bottom
            if ov_px > 0 and content_h_cur > 0 and ov_px >= content_h_cur - 2:
                continue

            # 内存安全保护：若当前画布已达到或将超过 max_dim，停止追加或按需截断
            projected_h = canvas.shape[0] + max(0, cur_slice.shape[0] - ov_px)
            if projected_h > max_dim:
                avail = max_dim - canvas.shape[0] + ov_px
                if avail <= ov_px + 4:
                    truncated = True
                    break
                cur_slice = cur_slice[:avail, :]
                truncated = True

            y_seam = max(0, canvas.shape[0] - ov_px)
            canvas = self._blend_vertical(canvas, cur_slice, overlap_px=ov_px, feather_px=feather_px)
            used_frames += 1
            seams.append({
                "frame_index": i,
                "position_px": int(y_seam),
                "overlap_px": int(ov_px),
                "confidence": float(conf),
            })
            if truncated:
                break

        if transposed:
            canvas = np.ascontiguousarray(np.transpose(canvas, (1, 0, 2)))

        # 最终严格限制输出双边 <= max_dim
        h, w = canvas.shape[:2]
        if max(h, w) > max_dim:
            sc = max_dim / float(max(h, w))
            canvas = cv2.resize(
                canvas,
                (max(1, int(round(w * sc))), max(1, int(round(h * sc)))),
                interpolation=cv2.INTER_AREA,
            )
            h, w = canvas.shape[:2]

        created_tmp = output_path is None
        if created_tmp:
            tmp_file = tempfile.NamedTemporaryFile(prefix="mtools_stitch_", suffix=".png", delete=False)
            out_p = Path(tmp_file.name)
            tmp_file.close()
        else:
            out_p = Path(output_path)
            out_p.parent.mkdir(parents=True, exist_ok=True)

        try:
            pil_out = Image.fromarray(canvas, mode="RGB")
            pil_out.save(out_p, format="PNG")
        except Exception:
            if created_tmp:
                out_p.unlink(missing_ok=True)
            raise

        return {
            "output_path": str(out_p),
            "width": int(w),
            "height": int(h),
            "frame_count": int(used_frames),
            "input_count": int(len(image_paths)),
            "deduped_count": int(len(deduped)),
            "sticky_top_px": int(sticky_top),
            "sticky_bottom_px": int(sticky_bottom),
            "seams": seams,
            "direction": norm_dir,
            "truncated": bool(truncated),
        }
