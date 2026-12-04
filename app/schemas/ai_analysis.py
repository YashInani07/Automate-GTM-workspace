from pydantic import BaseModel, ConfigDict
from typing import List
from datetime import datetime

class AIAnalysisResponse(BaseModel):
    id: int
    company_id: int
    summary: str
    pain_points: List[str]
    buying_signals: List[str]
    outreach_context: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
