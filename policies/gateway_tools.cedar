// Factor — AgentCore Gateway tool policy.
//
// Enforced by the AgentCore policy engine attached to the Gateway. Gateway
// policy is default-deny: a tool call is allowed only if a permit below
// matches and no forbid does. {{GATEWAY_ARN}} is filled in at deploy time.
// Tool actions are named <target-name>___<tool-name>.

// Agents may list the contracts in a deal room.
permit (
    principal,
    action == AgentCore::Action::"corpus-tools___list_deal_documents",
    resource == AgentCore::Gateway::"{{GATEWAY_ARN}}"
);

// Agents may search the contract corpus.
permit (
    principal,
    action == AgentCore::Action::"corpus-tools___search_contract_corpus",
    resource == AgentCore::Gateway::"{{GATEWAY_ARN}}"
);

// No single search may ask for more than 20 passages.
forbid (
    principal,
    action == AgentCore::Action::"corpus-tools___search_contract_corpus",
    resource == AgentCore::Gateway::"{{GATEWAY_ARN}}"
)
when {
    context.input has top_k && context.input.top_k > 20
};
