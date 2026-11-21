"""Strict semantic boundary. No keyword routing or business operations."""
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Target = Literal['accounts','bills','planning','contacts','transfer','collection','cards','subscriptions',
                 'wealth','calendar','scheduled_tasks','shops','time','capabilities']

class ChatTurn(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    role: Literal['user','assistant']
    # Stored assistant replies can exceed the client-history input limit.
    # The shared LLM client still enforces its whole-request byte budget.
    content: str = Field(min_length=1)

class ScopeRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    message: str = Field(min_length=1, max_length=2000)
    history: list[ChatTurn] = Field(default_factory=list, max_length=12)
    trusted_context: dict[str, Any] = Field(default_factory=dict)

    @field_validator('message')
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError('empty_input')
        return value

class ScopeDecision(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    action: Literal['allow','guide','clarify','partial']
    reason: Literal['supported','banking_knowledge','adjacent_unavailable',
                    'off_topic','unclear','mixed']
    domain: Literal['banking','shops','calendar','general'] = Field(
        description='粗粒度领域：所有账户、账单、预算、卡片、订阅、理财等均banking；店铺shops；日程/定时/时间calendar；其他general。不是目录的细分domain。')
    allowed_goals: list[str] = Field(default_factory=list, max_length=3)
    explanation: str = Field(min_length=1, max_length=160)
    guidance_targets: list[Target] = Field(default_factory=list, max_length=2)

    @field_validator('allowed_goals')
    @classmethod
    def bounded_goals(cls, value):
        if any(not goal.strip() or len(goal) > 160 for goal in value):
            raise ValueError('invalid_goal_description')
        return value

    @model_validator(mode='after')
    def consistent(self):
        valid = {'allow':{'supported','banking_knowledge'},
                 'guide':{'adjacent_unavailable','off_topic'},
                 'clarify':{'unclear'}, 'partial':{'mixed'}}
        if self.reason not in valid[self.action]:
            raise ValueError('inconsistent_action_reason')
        if self.action == 'partial' and not self.allowed_goals:
            raise ValueError('mixed_request_needs_allowed_goal')
        if self.action != 'partial' and self.allowed_goals:
            raise ValueError('goals_only_for_partial')
        return self

class ScopeCheckError(Exception):
    """Operational failure, deliberately not a ScopeDecision or topic rejection."""
    def __init__(self, code='SCOPE_CHECK_FAILED'):
        self.code = code
        super().__init__(code)
