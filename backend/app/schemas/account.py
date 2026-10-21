from typing import Literal

from pydantic import BaseModel


class AccountDeleteRequest(BaseModel):
    """Yanlışlıkla silmeye karşı açık onay; istemci "SİL" yazdırıp sonra ``true`` yollar."""

    confirm: Literal[True]
