# -*- coding: utf-8 -*-
"""ONNX Runtime 辅助工具函数。

提供统一的SessionOptions配置和Provider配置功能，避免重复代码。

使用指南（从简单到复杂）:
---------
1. 最简单（推荐）：使用 create_onnx_session() - 一行代码搞定
   >>> session = create_onnx_session(
   ...     model_path=Path("model.onnx"),
   ...     config_service=config_service
   ... )
   >>> result = session.run(None, {'input': data})

2. 需要配置对象：使用 create_onnx_session_config()
   >>> sess_options, providers = create_onnx_session_config(
   ...     config_service=config_service,
   ...     model_path=model_path
   ... )
   >>> session = ort.InferenceSession(model_path, sess_options, providers)

3. 单独配置某一部分：分别使用 create_session_options() 和 create_provider_options()
   >>> sess_options = create_session_options(cpu_threads=4, execution_mode="parallel")
   >>> providers = create_provider_options(config_service=config_service)
   >>> session = ort.InferenceSession(model_path, sess_options, providers)

4. 完全自定义：直接手动配置 SessionOptions 和 Providers

5. 获取设备信息：使用 get_device_display_name()
   >>> device_name = get_device_display_name(gpu_device_id=0)
   >>> print(device_name)  # 如 "NVIDIA GeForce RTX 4090 (CUDA)"
"""

import os
from pathlib import Path
from typing import Optional, Tuple, List, Union, TYPE_CHECKING, Any, Dict

if TYPE_CHECKING:
    import onnxruntime as ort
    from services import ConfigService


_ort_import_error: str = ""
_ort_cached = None
_ort_tried = False


def _get_ort():
    """延迟导入 onnxruntime，避免模块加载时 DLL 路径未就绪导致的导入失败。"""
    global _ort_import_error, _ort_cached, _ort_tried
    if _ort_tried:
        return _ort_cached
    _ort_tried = True
    try:
        import onnxruntime as _ort
        _ort_import_error = ""
        _ort_cached = _ort
        return _ort
    except Exception as e:
        import traceback
        import logging
        _log = logging.getLogger(__name__)
        _ort_import_error = f"{type(e).__name__}: {e}"
        _log.warning("onnxruntime 导入失败: %s", _ort_import_error)
        _log.debug("onnxruntime 导入异常详情:\n%s", traceback.format_exc())
        _diagnose_ort_dll(_log)
        return None


def _diagnose_ort_dll(log):
    """诊断 onnxruntime DLL 问题，输出到日志。"""
    import site
    try:
        sp_dirs = []
        try:
            sp_dirs.extend(site.getsitepackages())
        except Exception:
            pass
        _sp_env = os.environ.get("SERIOUS_PYTHON_SITE_PACKAGES", "")
        if _sp_env:
            sp_dirs.append(_sp_env)
        for sp in sp_dirs:
            capi = Path(sp) / "onnxruntime" / "capi"
            if capi.is_dir():
                files = [f.name for f in capi.iterdir() if f.suffix in ('.dll', '.pyd', '.so', '.dylib')]
                log.warning("  onnxruntime/capi 目录 (%s) 包含 %d 个库文件: %s", capi, len(files), files)
            else:
                log.warning("  onnxruntime/capi 目录不存在: %s", capi)
    except Exception as ex:
        log.warning("  DLL 诊断失败: %s", ex)


# 缓存检测到的 Provider 类型，避免重复检测
_cached_provider_type: Optional[str] = None
# 缓存 CUDA 设备数量
_cached_cuda_device_count: Optional[int] = None


def _get_cuda_device_count() -> int:
    """获取 CUDA 可见的 GPU 设备数量。
    
    使用 nvidia-smi 检测，确保与 CUDA 一致。
    
    注意：这与 WMI 检测到的 GPU 数量可能不同，因为：
    - WMI 检测所有显示适配器（包括 Intel/AMD 集成显卡）
    - CUDA 只能看到 NVIDIA GPU
    
    Returns:
        CUDA 设备数量，如果无法检测则返回 0
    """
    global _cached_cuda_device_count
    
    if _cached_cuda_device_count is not None:
        return _cached_cuda_device_count
    
    # 使用 nvidia-smi 获取 CUDA 设备数量
    try:
        import subprocess
        result = subprocess.run(
            ['nvidia-smi', '--query-gpu=name', '--format=csv,noheader'],
            capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0:
            # 每行一个 GPU
            lines = [l.strip() for l in result.stdout.strip().split('\n') if l.strip()]
            _cached_cuda_device_count = len(lines)
            return _cached_cuda_device_count
    except Exception:
        pass
    
    # 未检测到 NVIDIA GPU
    _cached_cuda_device_count = 0
    return _cached_cuda_device_count


def _validate_cuda_device_id(device_id: int) -> int:
    """验证 CUDA device_id 是否有效，无效则回退到 0。
    
    Args:
        device_id: 用户配置的设备 ID
        
    Returns:
        有效的设备 ID（0 到 device_count-1）
    """
    cuda_count = _get_cuda_device_count()
    
    if device_id < 0 or device_id >= cuda_count:
        # 设备 ID 无效，回退到 0
        from utils.logger import logger
        logger.warning(
            f"CUDA device_id={device_id} 无效（只有 {cuda_count} 个 CUDA 设备），已回退到 device_id=0"
        )
        return 0
    
    return device_id


def get_primary_provider() -> str:
    """获取当前环境的主要 GPU 加速 Provider。
    
    Returns:
        Provider 名称，如 "CUDA", "DirectML", "CoreML", "ROCm", "CPU"
    """
    global _cached_provider_type
    
    if _cached_provider_type is not None:
        return _cached_provider_type
    
    ort = _get_ort()
    if ort is None:
        _cached_provider_type = "CPU"
        return _cached_provider_type
    
    available = ort.get_available_providers()
    
    if 'CUDAExecutionProvider' in available:
        _cached_provider_type = "CUDA"
    elif 'DmlExecutionProvider' in available:
        _cached_provider_type = "DirectML"
    elif 'CoreMLExecutionProvider' in available:
        _cached_provider_type = "CoreML"
    elif 'ROCMExecutionProvider' in available:
        _cached_provider_type = "ROCm"
    elif 'OpenVINOExecutionProvider' in available:
        _cached_provider_type = "OpenVINO"
    else:
        _cached_provider_type = "CPU"
    
    return _cached_provider_type


def get_device_display_name(gpu_device_id: int = 0, use_gpu: bool = True) -> str:
    """获取设备的显示名称（结合硬件信息和加速方式）。
    
    Args:
        gpu_device_id: GPU 设备 ID
        use_gpu: 是否使用 GPU
        
    Returns:
        设备显示名称，如 "NVIDIA GeForce RTX 4090 (CUDA)" 或 "CPU"
    """
    if not use_gpu:
        return "CPU"
    
    provider = get_primary_provider()
    
    if provider == "CPU":
        return "CPU"
    
    # 获取实际的 GPU 设备信息
    try:
        from utils.platform_utils import get_gpu_devices
        gpus = get_gpu_devices()
        
        if gpu_device_id < len(gpus):
            gpu_name = gpus[gpu_device_id].get("name", "Unknown GPU")
            return f"{gpu_name} ({provider})"
        elif gpus:
            # 如果指定的 ID 超出范围，使用第一个 GPU
            gpu_name = gpus[0].get("name", "Unknown GPU")
            return f"{gpu_name} ({provider})"
    except Exception:
        pass
    
    return f"GPU {gpu_device_id} ({provider})"


def is_directml_provider() -> bool:
    """检查当前是否使用 DirectML Provider。
    
    DirectML 有特殊的配置要求。
    """
    return get_primary_provider() == "DirectML"


def get_sherpa_provider() -> str:
    """获取 sherpa-onnx 应使用的 provider 字符串。

    标准版 (pip install sherpa-onnx) 仅支持 CPU。
    CUDA 版 (sherpa-onnx==x.y.z+cuda) 支持 ``provider="cuda"``。

    根据构建变体 ``BUILD_CUDA_VARIANT`` 和全局 GPU 加速设置决定
    返回 ``"cpu"`` 或 ``"cuda"``。
    """
    try:
        from constants import BUILD_CUDA_VARIANT
    except ImportError:
        return "cpu"

    if BUILD_CUDA_VARIANT not in ("cuda", "cuda_full"):
        return "cpu"

    try:
        from services import ConfigService
        cfg = ConfigService()
        if not cfg.get_config_value("gpu_acceleration", True):
            return "cpu"
    except Exception:
        pass

    return "cuda"


def configure_memory_safety(options):
    """避开 Apple Silicon 连续变化输入触发的 KleidiAI 缓存增长。"""
    import sys
    if sys.platform == "darwin":
        options.add_session_config_entry("mlas.disable_kleidiai", "1")


def create_session_options(
    enable_memory_arena: bool = True,
    enable_mem_pattern: bool = True,
    enable_mem_reuse: bool = True,
    cpu_threads: int = 0,
    execution_mode: str = "sequential",
    enable_model_cache: bool = False,
    model_path: Optional[Path] = None,
    auto_optimize_for_provider: bool = True
) -> Any:  # ort.SessionOptions
    """创建统一配置的SessionOptions。
    
    Args:
        enable_memory_arena: 是否启用CPU内存池
        enable_mem_pattern: 是否启用内存模式优化
        enable_mem_reuse: 是否启用内存重用
        cpu_threads: CPU推理线程数，0=自动检测
        execution_mode: 执行模式（sequential/parallel）
        enable_model_cache: 是否启用模型缓存优化
        model_path: 模型路径（用于缓存）
        auto_optimize_for_provider: 是否根据 Provider 自动优化配置
            - DirectML 需要禁用 mem_pattern 并使用 sequential 模式
        
    Returns:
        配置好的SessionOptions对象
    """
    ort = _get_ort()
    if ort is None:
        raise ImportError(f"需要安装 onnxruntime 库 ({_ort_import_error})" if _ort_import_error else "需要安装 onnxruntime 库")
    
    sess_options = ort.SessionOptions()
    configure_memory_safety(sess_options)
    
    # DirectML 特殊处理：需要禁用 mem_pattern 和使用 sequential 模式
    # 参考: https://onnxruntime.ai/docs/execution-providers/DirectML-ExecutionProvider.html
    if auto_optimize_for_provider and is_directml_provider():
        enable_mem_pattern = False
        execution_mode = "sequential"
    
    # 基础内存优化（可按需关闭以便更好释放）
    sess_options.enable_mem_pattern = enable_mem_pattern
    sess_options.enable_mem_reuse = enable_mem_reuse
    sess_options.enable_cpu_mem_arena = enable_memory_arena
    
    # 图优化
    sess_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    
    # 日志级别（ERROR）
    sess_options.log_severity_level = 3
    
    # CPU线程数
    if cpu_threads > 0:
        sess_options.intra_op_num_threads = cpu_threads
        sess_options.inter_op_num_threads = cpu_threads
    
    # 执行模式
    if execution_mode == "parallel":
        sess_options.execution_mode = ort.ExecutionMode.ORT_PARALLEL
    else:
        sess_options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    
    # 模型缓存：若磁盘已存在最新 .optimized.onnx 则由加载方直接复用；否则首次写出优化图（跳过带外部 .data 权重的分片模型）
    if enable_model_cache and model_path:
        has_ext_data = (
            Path(f"{model_path}.data").is_file()
            or model_path.with_suffix(".onnx.data").is_file()
            or model_path.with_suffix(".data").is_file()
        )
        if not has_ext_data:
            cache_path = model_path.with_suffix('.optimized.onnx')
            try:
                if cache_path.is_file() and cache_path.stat().st_size > 128 and cache_path.stat().st_mtime >= model_path.stat().st_mtime:
                    sess_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
                else:
                    sess_options.optimized_model_filepath = str(cache_path)
            except OSError:
                pass

    return sess_options


def create_provider_options(
    use_gpu: bool = True,
    gpu_device_id: int = 0,
    gpu_memory_limit: int = 8192,
    config_service: Optional['ConfigService'] = None,
    allowed_providers: Optional[tuple[str, ...]] = None,
    allow_darwin_gpu: bool = False,
    enable_model_cache: Optional[bool] = None,
    model_path: Optional[Path] = None,
    coreml_compute_units: str = "CPUAndGPU",
) -> List[Union[str, Tuple[str, dict]]]:
    """创建统一的Execution Provider配置。
    
    Args:
        use_gpu: 是否使用GPU加速（如果提供config_service，会优先读取gpu_acceleration配置）
        gpu_device_id: GPU设备ID
            - CUDA: ✅ 支持多 GPU 选择
            - ROCm: ✅ 支持多 GPU 选择
            - DirectML: ❌ 不支持，默认使用 Windows "首要 GPU"
            - CoreML: ❌ 通常只有一个设备
        gpu_memory_limit: GPU内存限制（MB）
            - 仅对 CUDA Provider 有效
            - DirectML (Windows) 不支持此参数，显存由系统自动管理
        config_service: 配置服务实例（可选，用于读取gpu_acceleration配置）
        allowed_providers: 模型支持的加速后端，CPU 始终可用
        
    Returns:
        Provider列表
    """
    ort = _get_ort()
    if ort is None:
        raise ImportError(f"需要安装 onnxruntime 库 ({_ort_import_error})" if _ort_import_error else "需要安装 onnxruntime 库")
    
    # 如果提供了config_service，优先读取gpu_acceleration配置
    if config_service is not None:
        use_gpu = config_service.get_config_value("gpu_acceleration", use_gpu)
    
    # macOS 默认仅对已移入后台线程并做静态尺寸缓存的视频/图像引擎开启 CoreML Metal GPU
    import platform as _platform
    if _platform.system() == "Darwin" and not allow_darwin_gpu:
        use_gpu = False
    
    providers = []
    
    if use_gpu:
        available_providers = ort.get_available_providers()
        if allowed_providers is not None:
            available_providers = [p for p in available_providers if p in allowed_providers]
        
        # 1. CUDA (NVIDIA GPU) - 支持完整的设备配置
        if 'CUDAExecutionProvider' in available_providers:
            # 验证 device_id 是否有效（CUDA 设备数量可能少于 WMI 检测到的 GPU 数量）
            valid_device_id = _validate_cuda_device_id(gpu_device_id)
            from utils.inference_memory import cuda_memory_limit
            memory_limit = cuda_memory_limit(gpu_memory_limit, valid_device_id)
            providers.append(('CUDAExecutionProvider', {
                'device_id': valid_device_id,
                'arena_extend_strategy': 'kSameAsRequested',
                'gpu_mem_limit': memory_limit * 1024 * 1024,
                # ONNX Runtime 中 'DEFAULT' 实际映射为 EXHAUSTIVE 穷举搜索，首次运行会在每层卷积上耗时数十秒并占满显存导致 Windows 卡死
                'cudnn_conv_algo_search': 'HEURISTIC',
                'do_copy_in_default_stream': True,
            }))
        # 2. DirectML (Windows 通用 GPU)
        elif 'DmlExecutionProvider' in available_providers:
            providers.append('DmlExecutionProvider')
        # 3. CoreML (macOS Apple Silicon Metal GPU)
        elif 'CoreMLExecutionProvider' in available_providers:
            cml_opts = {
                'ModelFormat': 'MLProgram',
                'MLComputeUnits': coreml_compute_units or 'CPUAndGPU',
            }
            eff_cache = (
                enable_model_cache
                if enable_model_cache is not None
                else (config_service.get_config_value("onnx_enable_model_cache", True) if config_service is not None else True)
            )
            if eff_cache and model_path is not None:
                try:
                    cu_tag = str(cml_opts.get('MLComputeUnits', 'cpuandgpu')).lower()
                    cml_cache_dir = model_path.parent / ".coreml_cache" / f"{model_path.stem}_{cu_tag}"
                    cml_cache_dir.mkdir(parents=True, exist_ok=True)
                    cml_opts['ModelCacheDirectory'] = str(cml_cache_dir)
                except OSError:
                    pass
            providers.append(('CoreMLExecutionProvider', cml_opts))
        # 4. ROCm (AMD) - 支持 device_id
        elif 'ROCMExecutionProvider' in available_providers:
            providers.append(('ROCMExecutionProvider', {
                'device_id': gpu_device_id,
            }))
        # 5. OpenVINO (Intel)
        elif 'OpenVINOExecutionProvider' in available_providers:
            providers.append('OpenVINOExecutionProvider')
    
    # CPU作为后备
    providers.append('CPUExecutionProvider')
    
    return providers


def get_session_device_info(session: Any) -> Dict[str, Any]:
    """获取 ONNX Runtime 会话实际使用的设备信息。
    
    Args:
        session: ONNX Runtime InferenceSession 对象
        
    Returns:
        包含设备信息的字典:
        - provider: 实际使用的 Provider 名称
        - device_name: 设备显示名称
        - is_gpu: 是否使用 GPU
    """
    if session is None:
        return {"provider": "Unknown", "device_name": "Unknown", "is_gpu": False}
    
    try:
        providers = session.get_providers()
        if not providers:
            return {"provider": "CPU", "device_name": "CPU", "is_gpu": False}
        
        primary_provider = providers[0]
        
        # 解析 Provider 名称
        provider_name = primary_provider
        if isinstance(primary_provider, tuple):
            provider_name = primary_provider[0]
        
        is_gpu = provider_name != 'CPUExecutionProvider'
        
        # 获取简短的 Provider 名称
        short_name = provider_name.replace('ExecutionProvider', '')
        
        # 获取设备显示名称
        if is_gpu:
            device_name = get_device_display_name(gpu_device_id=0, use_gpu=True)
        else:
            device_name = "CPU"
        
        return {
            "provider": short_name,
            "device_name": device_name,
            "is_gpu": is_gpu,
        }
    except Exception:
        return {"provider": "Unknown", "device_name": "Unknown", "is_gpu": False}


def create_onnx_session_config(
    config_service: Optional['ConfigService'] = None,
    gpu_device_id: Optional[int] = None,
    gpu_memory_limit: Optional[int] = None,
    enable_memory_arena: Optional[bool] = None,
    enable_mem_pattern: Optional[bool] = None,
    enable_mem_reuse: Optional[bool] = None,
    cpu_threads: Optional[int] = None,
    execution_mode: Optional[str] = None,
    enable_model_cache: Optional[bool] = None,
    model_path: Optional[Path] = None,
    auto_optimize_for_provider: bool = True,
    allow_darwin_gpu: bool = False,
    use_gpu: Optional[bool] = None,
    coreml_compute_units: str = "CPUAndGPU",
) -> Tuple[Any, List[Union[str, Tuple[str, dict]]]]:
    """创建完整的ONNX Runtime会话配置（SessionOptions + Providers）。
    
    这是一个便捷函数，组合了 create_session_options 和 create_provider_options。
    如果提供 config_service，会自动从配置中读取相关参数。
    
    Args:
        config_service: 配置服务实例（可选，用于自动读取配置）
        gpu_device_id: GPU设备ID（None则从配置读取，默认0）
        gpu_memory_limit: GPU内存限制MB（None则从配置读取，默认8192）
        enable_memory_arena: 是否启用CPU内存池（None则从配置读取，默认False）
        enable_mem_pattern: 是否启用内存模式优化（None则从配置读取）
        enable_mem_reuse: 是否启用内存重用（None则从配置读取）
        cpu_threads: CPU推理线程数（None则从配置读取，默认0=自动）
        execution_mode: 执行模式sequential/parallel（None则从配置读取，默认sequential）
        enable_model_cache: 是否启用模型缓存（None则从配置读取，默认False）
        model_path: 模型路径（用于缓存）
        auto_optimize_for_provider: 是否根据 Provider 自动优化配置
            - DirectML 需要禁用 mem_pattern 并使用 sequential 模式
        
    Returns:
        (sess_options, providers) 元组
        
    Example:
        >>> sess_options, providers = create_onnx_session_config(
        ...     config_service=config_service,
        ...     model_path=model_path
        ... )
        >>> session = ort.InferenceSession(
        ...     str(model_path),
        ...     sess_options=sess_options,
        ...     providers=providers
        ... )
    """
    ort = _get_ort()
    if ort is None:
        raise ImportError(f"需要安装 onnxruntime 库 ({_ort_import_error})" if _ort_import_error else "需要安装 onnxruntime 库")
    
    # 从配置服务读取参数（如果提供且参数为None）
    if config_service is not None:
        if gpu_device_id is None:
            gpu_device_id = config_service.get_config_value("gpu_device_id", 0)
        if gpu_memory_limit is None:
            gpu_memory_limit = config_service.get_config_value("gpu_memory_limit", 8192)
        if enable_memory_arena is None:
            enable_memory_arena = config_service.get_config_value("gpu_enable_memory_arena", True)
        if enable_mem_pattern is None:
            enable_mem_pattern = config_service.get_config_value("onnx_enable_mem_pattern", True)
        if enable_mem_reuse is None:
            enable_mem_reuse = config_service.get_config_value("onnx_enable_mem_reuse", True)
        if cpu_threads is None:
            cpu_threads = config_service.get_config_value("onnx_cpu_threads", 0)
        if execution_mode is None:
            execution_mode = config_service.get_config_value("onnx_execution_mode", "sequential")
        if enable_model_cache is None:
            enable_model_cache = config_service.get_config_value("onnx_enable_model_cache", False)
    
    # 设置默认值（如果仍为None）
    if gpu_device_id is None:
        gpu_device_id = 0
    if gpu_memory_limit is None:
        gpu_memory_limit = 8192
    if enable_memory_arena is None:
        enable_memory_arena = False
    if enable_mem_pattern is None:
        enable_mem_pattern = True
    if enable_mem_reuse is None:
        enable_mem_reuse = True
    if cpu_threads is None:
        cpu_threads = 0
    if execution_mode is None:
        execution_mode = "sequential"
    if enable_model_cache is None:
        enable_model_cache = False
    
    # 创建 Providers（use_gpu=False 表示调用方强制 CPU，优先级高于全局 GPU 加速开关，用于显存不足降级）
    if use_gpu is False:
        providers = ["CPUExecutionProvider"]
    else:
        providers = create_provider_options(
            gpu_device_id=gpu_device_id,
            gpu_memory_limit=gpu_memory_limit,
            config_service=config_service,
            allow_darwin_gpu=allow_darwin_gpu,
            enable_model_cache=enable_model_cache,
            model_path=model_path,
            coreml_compute_units=coreml_compute_units,
        )

    first_prov = providers[0] if providers else "CPUExecutionProvider"
    first_prov_name = first_prov[0] if isinstance(first_prov, tuple) else first_prov
    # CoreML / CUDA / DirectML 各自具备原生编译缓存（如 .coreml_cache）；
    # 若写出 .optimized.onnx 会固化 CPU NCHWc 算子并切碎 CoreML MLProgram 分区导致数倍降速与双倍磁盘占用
    cpu_only_opt_cache = bool(enable_model_cache and first_prov_name == "CPUExecutionProvider")

    # 创建 SessionOptions
    sess_options = create_session_options(
        enable_memory_arena=enable_memory_arena,
        enable_mem_pattern=enable_mem_pattern,
        enable_mem_reuse=enable_mem_reuse,
        cpu_threads=cpu_threads,
        execution_mode=execution_mode,
        enable_model_cache=cpu_only_opt_cache,
        model_path=model_path,
        auto_optimize_for_provider=auto_optimize_for_provider,
    )

    return sess_options, providers


def create_onnx_session(
    model_path: Path,
    config_service: Optional['ConfigService'] = None,
    gpu_device_id: Optional[int] = None,
    gpu_memory_limit: Optional[int] = None,
    enable_memory_arena: Optional[bool] = None,
    enable_mem_pattern: Optional[bool] = None,
    enable_mem_reuse: Optional[bool] = None,
    cpu_threads: Optional[int] = None,
    execution_mode: Optional[str] = None,
    enable_model_cache: Optional[bool] = None,
    use_gpu: Optional[bool] = None,
    allow_darwin_gpu: bool = False,
    coreml_compute_units: str = "CPUAndGPU",
) -> Any:  # ort.InferenceSession
    """创建配置好的ONNX Runtime推理会话（一步到位）。
    
    这是最便捷的函数，直接返回配置好的InferenceSession对象。
    如果提供 config_service，会自动从配置中读取所有参数。
    
    Args:
        model_path: 模型文件路径
        config_service: 配置服务实例（可选，用于自动读取配置）
        gpu_device_id: GPU设备ID（None则从配置读取，默认0）
        gpu_memory_limit: GPU内存限制MB（None则从配置读取，默认8192）
        enable_memory_arena: 是否启用CPU内存池（None则从配置读取，默认False）
        cpu_threads: CPU推理线程数（None则从配置读取，默认0=自动）
        execution_mode: 执行模式sequential/parallel（None则从配置读取，默认sequential）
        enable_model_cache: 是否启用模型缓存（None则从配置读取，默认False）
        use_gpu: 传 False 强制使用 CPU（用于显存不足降级）；None 则按全局 GPU 加速设置自动选择
        
    Returns:
        配置好的 InferenceSession 对象
        
    Raises:
        FileNotFoundError: 模型文件不存在
        ImportError: onnxruntime 未安装
        
    Example:
        >>> # 最简单的用法 - 一行代码搞定
        >>> session = create_onnx_session(
        ...     model_path=Path("model.onnx"),
        ...     config_service=config_service
        ... )
        >>> 
        >>> # 自定义部分参数
        >>> session = create_onnx_session(
        ...     model_path=Path("model.onnx"),
        ...     config_service=config_service,
        ...     cpu_threads=4,
        ...     execution_mode="parallel"
        ... )
    """
    ort = _get_ort()
    if ort is None:
        raise ImportError(f"需要安装 onnxruntime 库 ({_ort_import_error})" if _ort_import_error else "需要安装 onnxruntime 库")
    
    if not model_path.exists():
        raise FileNotFoundError(f"模型文件不存在: {model_path}")
    
    # 获取配置
    sess_options, providers = create_onnx_session_config(
        config_service=config_service,
        gpu_device_id=gpu_device_id,
        gpu_memory_limit=gpu_memory_limit,
        enable_memory_arena=enable_memory_arena,
        enable_mem_pattern=enable_mem_pattern,
        enable_mem_reuse=enable_mem_reuse,
        cpu_threads=cpu_threads,
        execution_mode=execution_mode,
        enable_model_cache=enable_model_cache,
        model_path=model_path,
        use_gpu=use_gpu,
        allow_darwin_gpu=allow_darwin_gpu,
        coreml_compute_units=coreml_compute_units,
    )
    
    # 创建会话
    # 注意：确保模型路径使用 UTF-8 编码，避免 Windows GBK 编码问题
    # 若已开启磁盘模型缓存且存在有效的 .optimized.onnx，下次启动直接加载优化后模型免去重复图融合
    eff_enable_cache = (
        enable_model_cache
        if enable_model_cache is not None
        else (config_service.get_config_value("onnx_enable_model_cache", False) if config_service is not None else False)
    )
    first_prov = providers[0] if providers else "CPUExecutionProvider"
    first_prov_name = first_prov[0] if isinstance(first_prov, tuple) else first_prov

    load_target = model_path
    if eff_enable_cache and first_prov_name == "CPUExecutionProvider":
        opt_candidate = model_path.with_suffix(".optimized.onnx")
        try:
            if opt_candidate.is_file() and opt_candidate.stat().st_size > 128 and opt_candidate.stat().st_mtime >= model_path.stat().st_mtime:
                load_target = opt_candidate
        except OSError:
            pass

    model_path_str = str(load_target)
    try:
        # 尝试用 UTF-8 编码模型路径（用于 Windows GBK 环境）
        model_path_str.encode('utf-8')
    except UnicodeEncodeError:
        pass  # 如果路径本身无法编码为 UTF-8，ONNX Runtime 会处理错误
    try:
        session = ort.InferenceSession(
            model_path_str,
            sess_options=sess_options,
            providers=providers
        )
    except Exception as sess_err:
        if first_prov_name != "CPUExecutionProvider" and parse_onnx_error(sess_err)["type"] == "gpu_memory":
            import gc
            from utils import logger
            logger.warning(f"ONNX 会话 GPU 初始化显存不足 ({model_path.name})，自动降级至 CPU 模式: {sess_err}")
            gc.collect()
            session = ort.InferenceSession(
                model_path_str,
                sess_options=sess_options,
                providers=["CPUExecutionProvider"],
            )
        else:
            raise
    
    return session


def parse_onnx_error(error: Exception) -> Dict[str, Any]:
    """解析 ONNX Runtime 错误，返回友好的错误信息。
    
    Args:
        error: ONNX Runtime 抛出的异常
        
    Returns:
        包含以下键的字典:
        - type: 错误类型 ("gpu_memory", "cuda_not_available", "model_error", "unknown")
        - message: 用户友好的错误消息
        - suggestion: 建议的解决方案
        - original: 原始错误消息
    """
    error_msg = str(error).lower()
    original_msg = str(error)
    
    # 1. GPU 显存不足（覆盖 CUDA BFCArena、DirectML D3D12 E_OUTOFMEMORY 0x8007000E 及二次包装异常）
    if any(keyword in error_msg for keyword in [
        "available memory of",
        "smaller than requested bytes",
        "bfcarena::allocaterawinternal",
        "out of memory",
        "cuda out of memory",
        "failed to allocate",
        "memory allocation failed",
        "insufficient memory",
        "not enough memory",
        "not enough storage",
        "e_outofmemory",
        "8007000e",
        "device_out_of_gpu_memory",
        "bad_alloc",
        "显存不足",
    ]):
        return {
            "type": "gpu_memory",
            "message": "GPU 显存不足",
            "suggestion": (
                "建议：\n"
                "1. 在设置中降低 GPU 内存限制\n"
                "2. 关闭其他占用显存的程序\n"
                "3. 处理较小尺寸的图片/视频\n"
                "4. 切换到 CPU 模式运行"
            ),
            "original": original_msg,
        }
    
    # 2. CUDA / DirectML 运行时或驱动不匹配（注意须放在通用 "failed to load" 模型错误判断之前）
    if any(keyword in error_msg for keyword in [
        "ortsessionoptionsappendexecutionprovider_cuda",
        "failed to load shared library",
        "cuda driver",
        "cuda not available",
        "no cuda-capable device",
        "cudnn",
        "cublas",
        "cufft",
        "cudart",
        "cudarterror",
    ]):
        return {
            "type": "cuda_not_available",
            "message": "CUDA 运行时加载失败（动态库版本不匹配或缺失）",
            "suggestion": (
                "建议：\n"
                "1. 精简 CUDA 版需要本机安装匹配的 CUDA 12 + cuDNN 运行时（若本机为 CUDA 13 会报动态库缺失）\n"
                "2. 推荐改用内置完整运行时的 CUDA_FULL 安装包，或使用标准版（DirectML）\n"
                "3. 若使用 Tesla P40/V100 等 TCC 计算卡（不支持 DirectML），请务必安装 CUDA_FULL 版本"
            ),
            "original": original_msg,
        }

    if any(keyword in error_msg for keyword in [
        "dmlexecutionprovider",
        "d3d12",
        "dxgi",
        "887a0004",
    ]):
        return {
            "type": "gpu_not_supported",
            "message": "DirectML 图形加速初始化失败",
            "suggestion": (
                "建议：\n"
                "1. 若使用 Tesla P40/V100 等处于 TCC 模式的计算卡（无图形输出，不支持 DirectML），请改用 CUDA_FULL 版本\n"
                "2. 或在设置中暂时关闭 GPU 加速改用 CPU 模式"
            ),
            "original": original_msg,
        }
    
    # 3. 模型文件错误
    if any(keyword in error_msg for keyword in [
        "invalid model",
        "protobuf parsing failed",
        "onnx format",
        "model format",
        "failed to load",
    ]):
        return {
            "type": "model_error",
            "message": "模型文件损坏或格式错误",
            "suggestion": (
                "建议：\n"
                "1. 删除并重新下载模型\n"
                "2. 检查磁盘空间是否充足\n"
                "3. 检查网络下载是否完整"
            ),
            "original": original_msg,
        }
    
    # 4. 设备 ID 无效
    if "invalid device id" in error_msg:
        return {
            "type": "invalid_device",
            "message": "GPU 设备 ID 无效",
            "suggestion": (
                "建议：\n"
                "1. 在设置中选择正确的 GPU 设备\n"
                "2. 或将 GPU 设备设为 0（默认）"
            ),
            "original": original_msg,
        }
    
    # 5. 未知错误
    return {
        "type": "unknown",
        "message": "模型推理失败",
        "suggestion": "请查看日志获取详细错误信息，或尝试重新加载模型。",
        "original": original_msg,
    }


def get_friendly_error_message(error: Exception) -> str:
    """获取用户友好的错误消息（简短版本）。
    
    Args:
        error: ONNX Runtime 抛出的异常
        
    Returns:
        用户友好的错误消息字符串
    """
    parsed = parse_onnx_error(error)
    return f"{parsed['message']}。{parsed['suggestion'].split(chr(10))[1] if chr(10) in parsed['suggestion'] else parsed['suggestion']}"

