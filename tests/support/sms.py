"""测试用短信通道替换；产品运行时按 SMS_PROVIDER 选择通道。"""
from backend.app.security import sms


def set_sms_provider(provider) -> None:
    sms._provider = provider
