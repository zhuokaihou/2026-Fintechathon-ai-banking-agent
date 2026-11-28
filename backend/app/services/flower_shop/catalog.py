"""服务端权威花店商品目录。"""

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class FlowerProduct:
    product_id: str
    name: str
    description: str
    price_fen: int
    image_key: str
    search_aliases: tuple[str, ...] = ()

    def as_dict(self, *, include_aliases: bool = False) -> dict:
        fields = asdict(self)
        if not include_aliases:
            fields.pop("search_aliases")
        return {**fields, "price": self.price_fen / 100, "currency": "CNY"}


_PRODUCTS = (
    FlowerProduct(
        product_id="ROSE_CLASSIC",
        name="经典红玫瑰",
        description="11 枝红玫瑰与尤加利叶，适合表达爱意。",
        price_fen=9900,
        image_key="rose",
        search_aliases=('红玫瑰花束',),
    ),
    FlowerProduct(
        product_id="SUNSHINE",
        name="向日葵暖阳花束",
        description="向日葵与香槟玫瑰混搭，适合生日与祝福。",
        price_fen=19900,
        image_key="sunflower",
        search_aliases=('向日葵花束', '暖阳花束'),
    ),
    FlowerProduct(
        product_id="PREMIUM_GARDEN",
        name="花园臻选礼盒",
        description="进口花材礼盒；用于演示大额付款与 TOTP 流程。",
        price_fen=129900,
        image_key="premium",
        search_aliases=('花园礼盒', '鲜花礼盒'),
    ),
)

PRODUCTS_BY_ID = {product.product_id: product for product in _PRODUCTS}


def list_products(*, include_aliases: bool = False) -> list[dict]:
    return [product.as_dict(include_aliases=include_aliases) for product in _PRODUCTS]
