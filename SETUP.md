Install tools via `mise`:

```sh
mise install
```

---

Activate your `.venv`:

```sh
source .venv/bin/activate
```

---

[Optional] Set up an AWS MCP server. You have two options:

- The [AWS MCP server](https://docs.aws.amazon.com/agent-toolkit/latest/userguide/getting-started-aws-mcp-server.html) which can enables browsing the official docs and taking AWS console actions on your behalf through the API. If you choose this path, ensure that you're appropriately limiting IAM permissions.

- The [AWS Knowledge MCP server](https://awslabs.github.io/mcp/servers/aws-knowledge-mcp-server) which only enables browsing the official docs.

The above-linked setup docs don't mention it, but it's smart to scope the MCP server to your particular project. For instance:

```
claude mcp add aws-mcp https://aws-mcp.us-east-1.api.aws/mcp --transport http --scope local
```

This enables the MCP server for you—not others who clone the repo)—and scopes its enablement to this particular project.

---

[Optional] [Install AWS skills](https://docs.aws.amazon.com/agent-toolkit/latest/userguide/aws-cli.html) using the AWS CLI:

```
aws configure agent-toolkit
```

---
