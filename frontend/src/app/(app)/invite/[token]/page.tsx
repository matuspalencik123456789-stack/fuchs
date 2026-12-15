import { Card, CardTitle } from "@/components/ui/card";
import { AcceptInvitation } from "./accept-invitation";

export default async function InvitePage({ params }: { params: Promise<{ token: string }> }) {
  const { token } = await params;
  return (
    <main className="mx-auto mt-24 max-w-md px-4">
      <Card className="space-y-3">
        <CardTitle>Join organization</CardTitle>
        <p className="text-sm text-zinc-600 dark:text-zinc-400">
          You were invited to a Kampely organization. The invitation only works for the email address it was sent to.
        </p>
        <AcceptInvitation token={token} />
      </Card>
    </main>
  );
}
