import {
  ActionIcon,
  Alert,
  Autocomplete,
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
  IconCheck,
  IconChevronDown,
  IconChevronRight,
  IconFileZip,
  IconFolder,
  IconQuestionMark,
  IconRefresh,
  IconUpload,
} from "@tabler/icons-react";
import React, { useState } from "react";
import { useTranslation } from "react-i18next";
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
import { CancelJobButton } from "../job/CancelJobButton";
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
  const { t } = useTranslation();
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
  const lastJob = status?.last_job ?? null;

  const importDisabledReason =
    busyReason ??
    (scanBlocked || !hasScanDirectory
      ? t("jobs.takeout.noScanDirReason")
      : archiveCount === 0
        ? t("jobs.takeout.noArchivesReason")
        : undefined);

  const handleUploadFiles = async (files: File[]) => {
    const zipFiles = files.filter(file => file.name.toLowerCase().endsWith(".zip"));
    if (zipFiles.length === 0) {
      setUploadError(t("jobs.takeout.selectZipError"));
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
      setUploadError(
        error instanceof Error ? error.message : t("jobs.takeout.uploadFailed")
      );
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
          setLastQueuedMessage(
            result.alreadyRunning
              ? t("jobs.takeout.alreadyRunning")
              : t("jobs.takeout.queued")
          );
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
              <Title order={4}>{t("jobs.takeout.title")}</Title>
              <ActionIcon
                radius="xl"
                variant="light"
                size="xs"
                aria-label={t("jobs.takeout.helpAria")}
                aria-expanded={helpOpen}
                onClick={toggleHelp}
              >
                <IconQuestionMark size={14} />
              </ActionIcon>
            </Group>
            <Text fz="sm" c="dimmed">
              {t("jobs.takeout.subtitle")}
            </Text>
          </Stack>
        </Group>

        <Collapse expanded={helpOpen}>
          <Alert variant="light" color="blue">
            <Text fz="sm">{t("jobs.takeout.helpBody")}</Text>
          </Alert>
        </Collapse>

        <Tabs
          value={mode}
          onChange={value => setMode(value === "upload" ? "upload" : "server")}
        >
          <Tabs.List>
            <Tabs.Tab value="server" leftSection={<IconFolder size={16} />}>
              {t("jobs.takeout.tabServer")}
            </Tabs.Tab>
            <Tabs.Tab value="upload" leftSection={<IconUpload size={16} />}>
              {t("jobs.takeout.tabUpload")}
            </Tabs.Tab>
          </Tabs.List>

          <Tabs.Panel value="server" pt="md">
            <Stack gap="xs">
              <Group align="flex-end" gap="xs">
                <Autocomplete
                  label={t("jobs.takeout.sourceLabel")}
                  description={t("jobs.takeout.sourceDescription")}
                  placeholder={t("jobs.takeout.sourcePlaceholder")}
                  data={status?.available_subdirs ?? []}
                  value={serverSubdir}
                  onChange={setServerSubdir}
                  style={{ flex: 1 }}
                />
                <Button
                  variant="default"
                  leftSection={<IconRefresh size={16} />}
                  loading={statusQuery.isFetching}
                  onClick={() => void statusQuery.refetch()}
                >
                  {t("jobs.takeout.refresh")}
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
                      {t("jobs.takeout.selectZips")}
                    </Button>
                  )}
                </FileButton>
                <Text fz="xs" c="dimmed">
                  {t("jobs.takeout.chunkNote", { folder: TAKEOUT_UPLOAD_SUBDIR })}
                </Text>
              </Group>
              {uploadingFile && (
                <Stack gap={4}>
                  <Text fz="sm">
                    {t("jobs.takeout.uploadingFile", {
                      name: uploadingFile,
                      percent: uploadPercent,
                    })}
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
                {t("jobs.takeout.archivesBadge", {
                  count: status.archive_count,
                  size: formatBytes(status.total_size_bytes),
                })}
              </Badge>
              <Badge variant="light" color="green">
                {t("jobs.takeout.completedBadge", { count: status.completed_count })}
              </Badge>
              <Badge variant="light" color={status.remaining_count > 0 ? "yellow" : "gray"}>
                {t("jobs.takeout.remainingBadge", { count: status.remaining_count })}
              </Badge>
              {status.payload_count > 0 && (
                <Badge variant="outline" color="gray">
                  {t("jobs.takeout.payloadsBadge", { count: status.payload_count })}
                </Badge>
              )}
              {status.pending_sidecars > 0 && (
                <Badge variant="light" color="orange">
                  {t("jobs.takeout.pendingSidecarsBadge", {
                    count: status.pending_sidecars,
                  })}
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
                    {t("jobs.takeout.moreArchives", {
                      count: status.archives.length - 8,
                    })}
                  </Text>
                )}
              </Group>
            )}
          </Stack>
        )}

        <Stack gap="sm">
          <Radio.Group
            label={t("jobs.takeout.layoutLabel")}
            value={layout}
            onChange={value => setLayout(value === "relative" ? "relative" : "shard")}
          >
            <Group mt="xs">
              <Radio value="shard" label={t("jobs.takeout.layoutShard")} />
              <Radio value="relative" label={t("jobs.takeout.layoutRelative")} />
            </Group>
          </Radio.Group>

          <TextInput
            label={t("jobs.takeout.destLabel")}
            value={destSubdir}
            onChange={event => setDestSubdir(event.currentTarget.value)}
            maw={360}
          />

          <Switch
            label={t("jobs.takeout.keepJson")}
            checked={keepJson}
            onChange={event => setKeepJson(event.currentTarget.checked)}
          />
          <Switch
            label={t("jobs.takeout.scanAfter")}
            checked={scanAfterImport}
            onChange={event => setScanAfterImport(event.currentTarget.checked)}
          />
          <Switch
            label={t("jobs.takeout.deleteProcessed")}
            color="orange"
            checked={deleteProcessedZips}
            onChange={event => setDeleteProcessedZips(event.currentTarget.checked)}
          />
          {deleteProcessedZips && (
            <Alert color="orange" variant="light" icon={<IconAlertTriangle size={16} />}>
              <Text fz="sm">{t("jobs.takeout.deleteWarning")}</Text>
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
              {t("jobs.takeout.advanced")}
            </Button>
            <Collapse expanded={advancedOpen}>
              <Switch
                mt="xs"
                label={t("jobs.takeout.forceReplay")}
                checked={forceReplay}
                onChange={event => setForceReplay(event.currentTarget.checked)}
              />
            </Collapse>
          </div>
        </Stack>

        {runningTakeoutJob && (
          <Alert color="blue" variant="light">
            <Stack gap={6}>
              <Group justify="space-between" align="center">
                <Text fz="sm" fw={500}>
                  {t("jobs.takeout.runningProgress", {
                    current: runningTakeoutJob.progress_current ?? 0,
                    target: runningTakeoutJob.progress_target ?? "?",
                  })}
                </Text>
                <CancelJobButton job={runningTakeoutJob} />
              </Group>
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

        {lastJob && !runningTakeoutJob && (
          <Stack gap="xs">
            <Alert
              color={lastJob.failed || lastJob.errors > 0 ? "red" : "teal"}
              variant="light"
              icon={<IconCheck size={16} />}
              title={t("jobs.takeout.lastImportTitle")}
            >
              <Text fz="sm">
                {t("jobs.takeout.lastImportStats", {
                  zips: lastJob.zips_processed,
                  added: lastJob.media_added,
                  dedup: lastJob.media_deduplicated,
                  sidecars: lastJob.sidecars_associated,
                  errors: lastJob.errors,
                })}
              </Text>
            </Alert>
            {lastJob.sidecar_conflicts > 0 && (
              <Alert color="orange" variant="light" icon={<IconAlertTriangle size={16} />}>
                <Text fz="sm">
                  {t("jobs.takeout.conflictsNotice", {
                    count: lastJob.sidecar_conflicts,
                  })}
                </Text>
              </Alert>
            )}
          </Stack>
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
              {t("jobs.takeout.importButton")}
            </Button>
          </DisabledReason>
        </Group>
      </Stack>
    </SettingsCard>
  );
}
