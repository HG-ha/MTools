"""按需导入公开组件，避免启动时加载未使用的功能。"""

from importlib import import_module

_EXPORTS = {
    'AudioService': ('.audio_service', 'AudioService'),
    'SogouSearchService': ('.sogou_search_service', 'SogouSearchService'),
    'ConfigService': ('.config_service', 'ConfigService'),
    'EncodingService': ('.encoding_service', 'EncodingService'),
    'FFmpegService': ('.ffmpeg_service', 'FFmpegService'),
    'HttpService': ('.http_service', 'HttpService'),
    'WeatherService': ('.weather_service', 'WeatherService'),
    'WebSocketService': ('.websocket_service', 'WebSocketService'),
    'UpdateService': ('.update_service', 'UpdateService'),
    'UpdateInfo': ('.update_service', 'UpdateInfo'),
    'UpdateStatus': ('.update_service', 'UpdateStatus'),
    'AutoUpdater': ('.auto_updater', 'AutoUpdater'),
    'TranslateService': ('.translate_service', 'TranslateService'),
    'SUPPORTED_LANGUAGES': ('.translate_service', 'SUPPORTED_LANGUAGES'),
    'GlobalHotkeyService': ('.global_hotkey_service', 'GlobalHotkeyService'),
    'McpServerService': ('.mcp_server_service', 'McpServerService'),
    'ImageService': ('.image_service', 'ImageService'),
    'OCRService': ('.ocr_service', 'OCRService'),
    'VADService': ('.vad_service', 'VADService'),
    'VocalSeparationService': ('.vocal_separation_service', 'VocalSeparationService'),
    'SpeechRecognitionService': ('.speech_recognition_service', 'SpeechRecognitionService'),
    'FaceDetector': ('.face_detection_service', 'FaceDetector'),
    'FaceDetectionResult': ('.face_detection_service', 'FaceDetectionResult'),
    'IDPhotoService': ('.id_photo_service', 'IDPhotoService'),
    'IDPhotoParams': ('.id_photo_service', 'IDPhotoParams'),
    'IDPhotoResult': ('.id_photo_service', 'IDPhotoResult'),
    'SubtitleRemoveService': ('.subtitle_remove_service', 'SubtitleRemoveService'),
    'TTSService': ('.tts_service', 'TTSService'),
    'AISubtitleFixService': ('.ai_subtitle_fix_service', 'AISubtitleFixService'),
}

__all__ = list(_EXPORTS)

def __getattr__(name):
    if name not in _EXPORTS:
        raise AttributeError(f"{__name__!r} has no attribute {name!r}")
    module, attribute = _EXPORTS[name]
    value = getattr(import_module(module, __name__), attribute)
    globals()[name] = value
    return value
