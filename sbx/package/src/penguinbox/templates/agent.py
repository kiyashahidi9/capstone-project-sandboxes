from openai import OpenAI
from penguinbox import agent

client = OpenAI()   # no key in code: it comes from secrets.env (see the agent contract)

SYSTEM = "You are a coding agent. Use the tools to do the work in the sandbox."


@agent
def handle(message, history, sandbox):
    messages = [{"role": "system", "content": SYSTEM}, *history, {"role": "user", "content": message}]
    tools = sandbox.tools()

    while True:
        response = client.chat.completions.create(model="gpt-4.1", messages=messages, tools=tools.schemas)
        reply = response.choices[0].message
        messages.append(reply)
        results = tools.run(reply)   # records the reply and runs its tool calls in the sandbox
        if not results:
            return reply.content
        messages += results
