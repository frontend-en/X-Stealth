"""Account-owned product briefs for AI Studio."""

from datetime import datetime, timezone
from uuid import uuid4

from src.api.schemas import CatalogProduct, ProductBrief
from src.database import PostgresStore


class ProductNotFound(LookupError):
    pass


class ProductCatalog:
    def __init__(self, store: PostgresStore, user_id: str) -> None:
        self.store = store
        self.user_id = user_id

    def list(self) -> list[CatalogProduct]:
        return [
            CatalogProduct.model_validate(row)
            for row in self.store.list("products", user_id=self.user_id, order_by="updated_at DESC, id DESC")
        ]

    def get(self, product_id: str) -> CatalogProduct:
        row = self.store.get("products", product_id, user_id=self.user_id)
        if row is None:
            raise ProductNotFound("Product was not found.")
        return CatalogProduct.model_validate(row)

    def create(self, brief: ProductBrief) -> CatalogProduct:
        return self._save(f"product-{uuid4().hex}", brief)

    def update(self, product_id: str, brief: ProductBrief) -> CatalogProduct:
        current = self.get(product_id)
        return self._save(current.id, brief)

    def _save(self, product_id: str, brief: ProductBrief) -> CatalogProduct:
        product = CatalogProduct(
            id=product_id, userId=self.user_id, updatedAt=datetime.now(timezone.utc), **brief.model_dump(),
        )
        self.store.upsert(
            "products", product.model_dump(mode="json"), user_id=self.user_id, updated_at=product.updatedAt,
        )
        return product
