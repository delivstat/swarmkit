/**
 * A chat's greeting, shown until the first message: CopilotKit v1's `labels.initial`, which v2
 * puts in the welcome screen's `welcomeMessage` slot.
 */
export function Greeting({ text }: { text: string }): React.ReactElement {
	return <p className="px-4 pb-2 text-center text-muted-foreground text-sm">{text}</p>;
}
