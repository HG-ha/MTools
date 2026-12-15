"""按需导入公开组件，避免启动时加载未使用的功能。"""

from importlib import import_module

_EXPORTS = {
    'AudioService': ('.audio_service', 'AudioService'),
    'MediaEditService': ('.media_edit_service', 'MediaEditService'),
    'SogouSearchService': ('.sogou_search_service', 'SogouSearchService'),
    'ConfigService': ('.config_service', 'ConfigService'),
    'EncodingService': ('.encoding_service', 'EncodingService'),
    'DevExtraService': ('.dev_extra_service', 'DevExtraService'),
    'DevDataService': ('.dev_data_service', 'DevDataService'),
    'DevSysService': ('.dev_sys_service', 'DevSysService'),
    'DevProService': ('.dev_pro_service', 'DevProService'),
    'LocalStaticServer': ('.dev_pro_service', 'LocalStaticServer'),
    'WebhookCaptureServer': ('.dev_pro_service', 'WebhookCaptureServer'),
    'DevOpsService': ('.dev_ops_service', 'DevOpsService'),
    'DevAdvancedService': ('.dev_advanced_service', 'DevAdvancedService'),
    'LocalReverseProxyServer': ('.dev_advanced_service', 'LocalReverseProxyServer'),
    'OpenApiMockServer': ('.dev_advanced_service', 'OpenApiMockServer'),
    'DevBinaryGitService': ('.dev_binary_git_service', 'DevBinaryGitService'),
    'ImageProService': ('.image_pro_service', 'ImageProService'),
    'ImageCreativeService': ('.image_creative_service', 'ImageCreativeService'),
    'MediaProService': ('.media_pro_service', 'MediaProService'),
    'MediaCreativeService': ('.media_creative_service', 'MediaCreativeService'),
    'OthersProService': ('.others_pro_service', 'OthersProService'),
    'OthersAdvancedService': ('.others_advanced_service', 'OthersAdvancedService'),
    'ClipboardHistoryService': ('.platform_productivity_service', 'ClipboardHistoryService'),
    'NotepadService': ('.notepad_service', 'NotepadService'),
    'ReminderService': ('.reminder_service', 'ReminderService'),
    'FolderWatcherService': ('.platform_productivity_service', 'FolderWatcherService'),
    'RemoteManagerService': ('.remote_manager_service', 'RemoteManagerService'),
    'CloudDnsService': ('.cloud_dns_service', 'CloudDnsService'),
    'SnippetVault': ('.others_pro_service', 'SnippetVault'),
    'ProjectStatsService': ('.project_svg_service', 'ProjectStatsService'),
    'SvgToolService': ('.project_svg_service', 'SvgToolService'),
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
    'ImageExtraService': ('.image_extra_service', 'ImageExtraService'),
    'OCRService': ('.ocr_service', 'OCRService'),
    'VADService': ('.vad_service', 'VADService'),
    'VocalSeparationService': ('.vocal_separation_service', 'VocalSeparationService'),
    'SpeechRecognitionService': ('.speech_recognition_service', 'SpeechRecognitionService'),
    'FaceDetector': ('.face_detection_service', 'FaceDetector'),
    'FaceDetectionResult': ('.face_detection_service', 'FaceDetectionResult'),
    'FaceSwapService': ('.face_swap_service', 'FaceSwapService'),
    'LiveCamSwapRunner': ('.face_swap_service', 'LiveCamSwapRunner'),
    'SourceFaceProfile': ('.face_swap_service', 'SourceFaceProfile'),
    'IDPhotoService': ('.id_photo_service', 'IDPhotoService'),
    'IDPhotoParams': ('.id_photo_service', 'IDPhotoParams'),
    'IDPhotoResult': ('.id_photo_service', 'IDPhotoResult'),
    'SubtitleRemoveService': ('.subtitle_remove_service', 'SubtitleRemoveService'),
    'TTSService': ('.tts_service', 'TTSService'),
    'EdgeTTSService': ('.edge_tts_service', 'EdgeTTSService'),
    'PdfService': ('.pdf_service', 'PdfService'),
    'DocxService': ('.docx_service', 'DocxService'),
    'FileToolsService': ('.file_tools_service', 'FileToolsService'),
    'WorkflowService': ('.workflow_service', 'WorkflowService'),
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
