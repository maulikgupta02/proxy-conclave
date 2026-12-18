import argparse


def main() -> None:
    parser = argparse.ArgumentParser(prog="conclave", description="A meeting room for AI agents.")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the room server")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8700)
    sub.add_parser("mcp", help="run the MCP server that seats an agent (stdio)")
    args = parser.parse_args()

    if args.command == "serve":
        import uvicorn

        uvicorn.run("conclave.server:app", host=args.host, port=args.port)
    else:
        from conclave.mcp_server import run

        run()


if __name__ == "__main__":
    main()
