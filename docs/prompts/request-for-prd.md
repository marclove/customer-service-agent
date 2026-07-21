Let's build an LLM-powered customer service agent proof of concept. Before we get to building, let's brainstorm and define the high-level system architecture and write up a detailed PRD that the rest of the product engineering team can review and provide feedback on. From this PRD, we want to be able to derive:

- Job stories for application features
- Workflow(s) implemented by the agentic system
- Desired outcomes and the metrics to be used for measuring system performance
- Guardrails and constraints of our agentic system
- What use cases (and edge cases) our initial gold set evals should cover

## High-level product

An email arrives at the customer service email inbox. The system uses agent(s) to validate and evaluate the customer's message and crafts a grounded response that follows a set of rules. The system queues the response for human review/editing. The reviewed/edited response is emailed to the customer.

## Things we know

- The production application will utilize AWS infrastructure and likely utilize services like SES, S3, DynamoDB, EventBridge, and Lambda.
- The production application will utilize Lambda Durable Functions for durable execution of the workflow orchestration.
- This is a proof of concept that will only need to run locally. It does not need to send/receive _actual_ emails. It does not have the performance or reliability requirements of a production system. That said, we want our POC to have the same architectural shape of a potential production system.
- Our system should be durably executed, observable, utilize guardrails for input/output validation, and be grounded in retrieval.

## Tools at our disposal

- LocalStack
- AWS's durable functions testing SDK for Python (aws-durable-execution-sdk-python-testing) to simulate production infrastructure
- A development AWS account for deployment of the POC
