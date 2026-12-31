import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Collapse,
  FileButton,
  Group,
  Progress,
  Radio,
  Stack,
  Switch,
  Tabs,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { useDisclosure } from "@mantine/hooks";
import {
  IconAlertTriangle,
  IconChevronDown,
  IconChevronRight,
  IconFileZip,
  IconFolder,
  IconQuestionMark,
  IconRefresh,
  IconUpload,
} from "@tabler/icons-react";
import React, { useState } from "react";
import { queryClient } from "../../api_client/api";
import {
  TAKEOUT_UPLOAD_SUBDIR,
  takeoutKeys,
  uploadTakeoutZipChunked,
  useStartTakeoutImportMutation,
  useTakeoutStatusQuery,
  type TakeoutLayout,
} from "../../api_client/takeout/hooks";
import { useJobQueue } from "../../hooks/useJobQueue";
import { DisabledReason } from "../common/DisabledReason";
import { SettingsCard } from "./SettingsCard";

const JOB_IMPORT_TAKEOUT = 42;

type GoogleTakeoutCardProps = {
  busyReason?: string;
  scanBlocked: boolean;
  hasScanDirectory: boolean;
};

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GiB`;
}

export function GoogleTakeoutCard({
  busyReason,
  scanBlocked,
  hasScanDirectory,
}: GoogleTakeoutCardProps) {
  const [mode, setMode] = useState<"server" | "upload">("server");
  const [serverSubdir, setServerSubdir] = useState("TakeoutInbox");
  const [destSubdir, setDestSubdir] = useState("Takeout");
  const [layout, setLayout] = useState<TakeoutLayout>("shard");
  const [keepJson, setKeepJson] = useState(true);
  const [scanAfterImport, setScanAfterImport] = useState(true);
  const [deleteProcessedZips, setDeleteProcessedZips] = useState(false);
  const [forceReplay, setForceReplay] = useState(false);
  const [helpOpen, { toggle: toggleHelp }] = useDisclosure(false);
  const [advancedOpen, { toggle: toggleAdvanced }] = useDisclosure(false);
  const [uploadingFile, setUploadingFile] = useState<string | null>(null);
  const [uploadPercent, setUploadPercent] = useState(0);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [lastQueuedMessage, setLastQueuedMessage] = useState<string | null>(null);

  const activeSourceSubdir = mode === "upload" ? TAKEOUT_UPLOAD_SUBDIR : serverSubdir;
  const statusQuery = useTakeoutStatusQuery(activeSourceSubdir, destSubdir, hasScanDirectory);
  const startImport = useStartTakeoutImportMutation();
  const queue = useJobQueue();

  const runningTakeoutJob =
    queue.busy && queue.job?.job_type === JOB_IMPORT_TAKEOUT ? queue.job : null;
  const status = statusQuery.data;
  const archiveCount = status?.archive_count ?? 0;

  const importDisabledReason =
    busyReason ??
    (scanBlocked || !hasScanDirectory
      ? "A scan directory must be configured before importing Google Takeout archives."
      : archiveCount === 0
        ? "No .zip archives found in the selected source folder."
        : undefined);

  const handleUploadFiles = async (files: File[]) => {
    const zipFiles = files.filter(file => file.name.toLowerCase().endsWith(".zip"));
    if (zipFiles.length === 0) {
      setUploadError("Please select one or more .zip archives from Google Takeout.");
      return;
    }
    setUploadError(null);
    try {
      for (const file of zipFiles) {
        setUploadingFile(file.name);
        setUploadPercent(0);
        await uploadTakeoutZipChunked(file, pct => setUploadPercent(pct));
      }
      await queryClient.invalidateQueries({ queryKey: takeoutKeys.all });
    } catch (error) {
      setUploadError(error instanceof Error ? error.message : "Upload failed.");
    } finally {
      setUploadingFile(null);
      setUploadPercent(0);
    }
  };

  const handleStartImport = () => {
    setLastQueuedMessage(null);
    startImport.mutate(
      {
        source_subdir: activeSourceSubdir,
        dest_subdir: destSubdir,
        layout,
        keep_json: keepJson,
        delete_processed_zips: deleteProcessedZips,
        force_replay: forceReplay,
        scan_after_import: scanAfterImport,
      },
      {
        onSuccess: result => {
          if (result.alreadyRunning) {
            setLastQueuedMessage("A Google Takeout import is already running.");
          } else {
            setLastQueuedMessage("Google Takeout import queued in the background.");
          }
        },
      }
    );
  };

  return (
    <SettingsCard>
      <Stack gap="md">
        <Group justify="space-between" align="flex-start">
          <Stack gap={2}>
            <Group gap="xs">
              <Title order={4}>Google Takeout Import</Title>
              <ActionIcon
                radius="xl"
                variant="light"
                size="xs"
                aria-label="Google Takeout import help"
                aria-expanded={helpOpen}
                onClick={toggleHelp}
              >
                <IconQuestionMark size={14} />
              </ActionIcon>
            </Group>
            <Text fz="sm" c="dimmed">
              Stream photos, videos, and metadata directly from multi-part Google Takeout ZIP64
              archives without unzipping them first.
            </Text>
          </Stack>
        </Group>

        <Collapse expanded={helpOpen}>
          <Alert variant="light" color="blue">
            <Text fz="sm">
              Each media file is hashed with SHA-256 while streaming so overlapping annual exports
              deduplicate automatically. Cross-archive JSON sidecars are matched by export series
              and logical path, and differing sidecars for duplicate photos are preserved under{" "}
              <code>.takeout_sidecars/</code>.
            </Text>
          </Alert>
        </Collapse>

        <Tabs
          value={mode}
          onChange={value => setMode(value === "upload" ? "upload" : "server")}
        >
          <Tabs.List>
            <Tabs.Tab value="server" leftSection={<IconFolder size={16} />}>
              From Server Folder
            </Tabs.Tab>
            <Tabs.Tab value="upload" leftSection={<IconUpload size={16} />}>
              Upload ZIPs (Browser)
            </Tabs.Tab>
          </Tabs.List>

          <Tabs.Panel value="server" pt="md">
            <Stack gap="xs">
              <Group align="flex-end" gap="xs">
                <TextInput
                  label="Source subfolder (inside your library)"
                  description="Place multi-part takeout-*.zip files in this subfolder for zero-copy server-side streaming."
                  value={serverSubdir}
                  onChange={event => setServerSubdir(event.currentTarget.value)}
                  style={{ flex: 1 }}
                />
                <Button
                  variant="default"
                  leftSection={<IconRefresh size={16} />}
                  loading={statusQuery.isFetching}
                  onClick={() => void statusQuery.refetch()}
                >
                  Refresh
                </Button>
              </Group>
            </Stack>
          </Tabs.Panel>

          <Tabs.Panel value="upload" pt="md">
            <Stack gap="sm">
              <Group>
                <FileButton
                  onChange={files => void handleUploadFiles(files)}
                  accept=".zip,application/zip"
                  multiple
                  disabled={uploadingFile !== null || status?.allow_upload === false}
                >
                  {props => (
                    <Button
                      {...props}
                      variant="light"
                      leftSection={<IconUpload size={16} />}
                      loading={uploadingFile !== null}
                    >
                      Select Takeout .zip archives
                    </Button>
                  )}
                </FileButton>
                <Text fz="xs" c="dimmed">
                  Streams in 5 MiB chunks into <code>{TAKEOUT_UPLOAD_SUBDIR}</code>
                </Text>
              </Group>
              {uploadingFile && (
                <Stack gap={4}>
                  <Text fz="sm">
                    Uploading {uploadingFile} ({uploadPercent}%)
                  </Text>
                  <Progress value={uploadPercent} animated />
                </Stack>
              )}
              {uploadError && (
                <Alert color="red" variant="light">
                  <Text fz="sm">{uploadError}</Text>
                </Alert>
              )}
            </Stack>
          </Tabs.Panel>
        </Tabs>

        {status && (
          <Stack gap="xs">
            <Group gap="xs" wrap="wrap">
              <Badge
                variant="light"
                color={status.archive_count > 0 ? "blue" : "gray"}
                leftSection={<IconFileZip size={12} />}
              >
                {status.archive_count} archive{status.archive_count === 1 ? "" : "s"} (
                {formatBytes(status.total_size_bytes)})
              </Badge>
              <Badge variant="light" color="green">
                {status.completed_count} completed
              </Badge>
              <Badge variant="light" color={status.remaining_count > 0 ? "yellow" : "gray"}>
                {status.remaining_count} remaining
              </Badge>
              {status.payload_count > 0 && (
                <Badge variant="outline" color="gray">
                  {status.payload_count} stored payloads
                </Badge>
              )}
              {status.pending_sidecars > 0 && (
                <Badge variant="light" color="orange">
                  {status.pending_sidecars} pending sidecars
                </Badge>
              )}
            </Group>
            {status.archives.length > 0 && (
              <Group gap={6} wrap="wrap">
                {status.archives.slice(0, 8).map(item => (
                  <Badge
                    key={item.name}
                    size="sm"
                    variant={item.completed ? "filled" : "outline"}
                    color={item.errors > 0 ? "red" : item.completed ? "teal" : "blue"}
                  >
                    {item.name} ({formatBytes(item.size_bytes)})
                  </Badge>
                ))}
                {status.archives.length > 8 && (
                  <Text fz="xs" c="dimmed">
                    +{status.archives.length - 8} more
                  </Text>
                )}
              </Group>
            )}
          </Stack>
        )}

        <Stack gap="sm">
          <Radio.Group
            label="Storage layout"
            value={layout}
            onChange={value => setLayout(value === "relative" ? "relative" : "shard")}
          >
            <Group mt="xs">
              <Radio
                value="shard"
                label="Content-addressed shards (000–FFF, recommended for annual dedup)"
              />
              <Radio value="relative" label="Preserve Takeout folders (relative)" />
            </Group>
          </Radio.Group>

          <TextInput
            label="Destination subfolder"
            value={destSubdir}
            onChange={event => setDestSubdir(event.currentTarget.value)}
            maw={360}
          />

          <Switch
            label="Keep Google Takeout JSON sidecars (dates, GPS, descriptions)"
            checked={keepJson}
            onChange={event => setKeepJson(event.currentTarget.checked)}
          />
          <Switch
            label="Scan newly imported photos automatically"
            checked={scanAfterImport}
            onChange={event => setScanAfterImport(event.currentTarget.checked)}
          />
          <Switch
            label="Delete each .zip after it finishes with zero errors"
            color="orange"
            checked={deleteProcessedZips}
            onChange={event => setDeleteProcessedZips(event.currentTarget.checked)}
          />
          {deleteProcessedZips && (
            <Alert color="orange" variant="light" icon={<IconAlertTriangle size={16} />}>
              <Text fz="sm">
                Processed <code>.zip</code> archives will be permanently deleted once each archive
                completes with zero errors. Archives with errors are never deleted.
              </Text>
            </Alert>
          )}

          <div>
            <Button
              variant="subtle"
              size="xs"
              px={0}
              leftSection={
                advancedOpen ? <IconChevronDown size={14} /> : <IconChevronRight size={14} />
              }
              onClick={toggleAdvanced}
            >
              Advanced
            </Button>
            <Collapse expanded={advancedOpen}>
              <Switch
                mt="xs"
                label="Force replay already-completed archives"
                checked={forceReplay}
                onChange={event => setForceReplay(event.currentTarget.checked)}
              />
            </Collapse>
          </div>
        </Stack>

        {runningTakeoutJob && (
          <Alert color="blue" variant="light">
            <Stack gap={4}>
              <Text fz="sm" fw={500}>
                Importing Google Takeout archives ({runningTakeoutJob.progress_current ?? 0} of{" "}
                {runningTakeoutJob.progress_target ?? "?"})
              </Text>
              {runningTakeoutJob.progress_target ? (
                <Progress
                  value={Math.round(
                    ((runningTakeoutJob.progress_current ?? 0) /
                      runningTakeoutJob.progress_target) *
                      100
                  )}
                  animated
                />
              ) : null}
            </Stack>
          </Alert>
        )}

        {lastQueuedMessage && (
          <Alert color="teal" variant="light">
            <Text fz="sm">{lastQueuedMessage}</Text>
          </Alert>
        )}

        <Group justify="flex-end">
          <DisabledReason reason={importDisabledReason}>
            <Button
              leftSection={<IconFileZip size={16} />}
              disabled={importDisabledReason !== undefined || uploadingFile !== null}
              loading={startImport.isPending}
              onClick={handleStartImport}
            >
              Import Takeout ZIPs
            </Button>
          </DisabledReason>
        </Group>
      </Stack>
    </SettingsCard>
  );
}
