"""Оценка пар товаров: одинаковые объединяются, похожие, но разные — нет."""
from app.models import StoreProduct
from app.services.matching import AUTO_THRESHOLD, Item, _parse, score_pair


def item(store_id, name, brand=None, barcode=None, weighted=False, markdown=False):
    sp = StoreProduct(store_id=store_id, external_id=name, name=name, brand=brand, barcode=barcode,
                      is_weighted=weighted, is_markdown=markdown)
    parsed, parts, name_ph = _parse(sp)
    return Item(sp=sp, store_id=store_id, parsed=parsed, barcode=barcode, brand_parts=parts, name_ph=name_ph)


def score(a, b):
    res = score_pair(a, b)
    return None if res is None else res[0]


def test_same_barcode_matches():
    a = item(1, "ГОРОШЕК «BONDUELLE» ЗЕЛЕНЫЙ 425 МЛ", "BONDUELLE", "3083680048774")
    b = item(2, "Горошек Bonduelle нежный, 425 мл", "Bonduelle", "3083680048774")
    assert score_pair(a, b)[:2] == (1.0, "barcode")


def test_different_barcodes_never_match():
    a = item(1, "ГОРОШЕК «BONDUELLE» ЗЕЛЕНЫЙ 425 МЛ", "BONDUELLE", "3083680048774")
    b = item(2, "Горошек Bonduelle зеленый, 425 мл", "Bonduelle", "3083680002875")
    assert score_pair(a, b) is None


def test_same_product_different_spelling_matches():
    a = item(1, "МАЙОНЕЗ «МАХЕЕВЪ» С ПЕРЕПЕЛИНЫМ ЯЙЦОМ,ПРОВАНСАЛЬ 50,5% 770 Г", "МАХЕЕВЪ")
    b = item(2, "Майонез Махеевъ с перепелиным яйцом 50.5%, 770 г", "Махеевъ")
    assert score(a, b) >= AUTO_THRESHOLD


def test_transliterated_brand_matches():
    a = item(1, "ТУНЕЦ «СЕЛЕСТЕ» ФИЛЕ В МАСЛЕ,НАТУРАЛЬНЫЙ 140 Г", "СЕЛЕСТЕ")
    b = item(2, "Тунец Celeste филе натуральный 140 г", "Celeste")
    assert score(a, b) >= AUTO_THRESHOLD


def test_different_size_does_not_match():
    a = item(1, "Кетчуп Heinz томатный 550 г", "Heinz")
    b = item(2, "Кетчуп Heinz томатный 350 г", "Heinz")
    assert score_pair(a, b) is None


def test_different_fat_does_not_match():
    a = item(1, "Молоко Adal 3,2% 1 л", "Adal")
    b = item(2, "Молоко Adal 2,5% 1 л", "Adal")
    assert score_pair(a, b) is None


def test_different_brand_does_not_match():
    a = item(1, "Сметана Простоквашино 15% 300 г", "Простоквашино")
    b = item(2, "Сметана Бурёнка 15% 300 г", "Бурёнка")
    assert score_pair(a, b) is None


def test_assortment_goes_to_review_not_auto():
    a = item(1, "ЧИПСЫ «LAYS» В АССОРТИМЕНТЕ 70 Г", "LAYS")
    b = item(2, "Чипсы Lays шашлык, 70 г", "Lays")
    s = score(a, b)
    assert s is not None and s < AUTO_THRESHOLD


def test_markdown_items_are_not_matched():
    a = item(1, "Молоко Adal 3,2% 1 л", "Adal")
    b = item(2, "Дисконт: Молоко Adal 3,2% 1 л", "Adal", markdown=True)
    assert score_pair(a, b) is None


def test_weighted_vs_packed_with_same_barcode_rejected():
    a = item(1, "Сыр Ламбер 50% кг", "Ламбер", "4600000000009", weighted=True)
    b = item(2, "Сыр Ламбер 50% 230 г", "Ламбер", "4600000000009")
    assert score_pair(a, b) is None
