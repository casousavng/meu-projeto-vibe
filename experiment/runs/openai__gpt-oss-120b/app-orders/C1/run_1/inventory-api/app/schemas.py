from pydantic import BaseModel

class ItemRead(BaseModel):
    id: int
    name: str
    stock: int

    class Config:
        orm_mode = True
