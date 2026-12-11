"""حزمة Ton Meme Trader المحلية.

الوحدة الفعلية هي ``ton_meme_trader/ton_meme_trader.py`` (بوت Telegram).
هذا الملف يعرّف الحزمة ويعيد تصدير الواجهة العامة التي تستوردها الاختبارات:

    from ton_meme_trader import Store, TokenMarket, to_decimal, valid_address

بدونه يُستورد ``ton_meme_trader`` كحزمة namespace بلا هذه الأسماء، فتفشل
``python3 -m unittest discover -s ton_meme_trader/tests -t .`` عند الاستيراد.
"""

from .ton_meme_trader import Store, TokenMarket, to_decimal, valid_address

__all__ = ["Store", "TokenMarket", "to_decimal", "valid_address"]
